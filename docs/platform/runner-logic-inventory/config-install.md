# Runner logic inventory: configuration, installation and small modules

## Modules

- `src/agent_runner/__init__.py` | none - version constant only
- `src/agent_runner/__main__.py` | none - entry point only
- `src/agent_runner/cli.py` | MI-10
- `src/agent_runner/config.py` | AM-01, CR-27, CR-28, CR-29, CT-37, GA-15, GA-26, MI-01, MI-02, MI-03, MI-04, MI-05, MI-06, MI-07, MI-08, MI-09, MI-10, MI-11, MI-12, MI-13, MI-14, MQ-24, VM-50
- `src/agent_runner/errors.py` | none - error type only
- `src/agent_runner/encoding.py` | none - base64url coding only
- `src/agent_runner/files.py` | MI-15
- `src/agent_runner/failplace.py` | none - log and alarm formatting (`PassAlarm.CLEAN_PASSES` only debounces a log alarm)
- `src/agent_runner/jsontext.py` | none - formal check of a JSON value
- `src/agent_runner/logstamp.py` | none - log transport (`MAX_PENDING`, `CLOSE_S` only protect memory and exit)
- `src/agent_runner/httpshare.py` | none - shared transport (`GUEST_TRANSPORTS` is a memory bound)
- `src/agent_runner/inbox/__init__.py` | none - empty file
- `src/agent_runner/inbox/connect.py` | none - connect hook only
- `src/agent_runner/inbox/dispatch.py` | none - consumer registry only
- `src/agent_runner/inbox/hints.py` | none - wakes pull loop
- `src/agent_runner/inbox/tasks.py` | none - starts pull loop
- `src/agent_runner/inbox/pull.py` | AR-01, MI-16
- `src/agent_runner/pings/__init__.py` | none - empty file
- `src/agent_runner/pings/reconcile.py` | none - stores hub's pings (the scope filter to own live sessions is carrying out)
- `src/agent_runner/pings/journal.py` | none - records delivery, audits
- `src/agent_runner/pings/hints.py` | none - wakes reconcile only
- `src/agent_runner/pings/op_finished.py` | MI-17
- `src/agent_runner/pings/send.py` | MI-17
- `src/agent_runner/pings/subagent_finished.py` | MI-17
- `src/agent_runner/profiling/__init__.py` | none - docstring only
- `src/agent_runner/profiling/host.py` | none - runs fixed wrapper (`STOP_SECONDS` is process mechanics)
- `src/agent_runner/profiling/install.py` | none - installs pinned py-spy (the pin `VERSION`/`WHEEL_SHA256` is release content)
- `src/agent_runner/profiling/requests.py` | MI-18
- `src/agent_runner/retention/__init__.py` | none - empty file
- `src/agent_runner/retention/tasks.py` | MI-19
- `src/agent_runner/orchestrator/__init__.py` | none - docstring only
- `src/agent_runner/orchestrator/env.py` | none - collaborators (`RELAY_TIMEOUT_S` is a transport timeout)
- `src/agent_runner/orchestrator/gate.py` | none - applies the hub's `orchestrator_gate` with its own measurement of the serving VM
- `src/agent_runner/orchestrator/hints.py` | none - wakes reconcile only
- `src/agent_runner/orchestrator/moves.py` | MI-22, MI-45
- `src/agent_runner/orchestrator/journal.py` | MI-23
- `src/agent_runner/orchestrator/reconcile.py` | none - runs hub's items in order
- `src/agent_runner/orchestrator/store.py` | MI-24
- `src/agent_runner/orchestrator/work.py` | MI-20, MI-24, MI-45
- `src/agent_runner/orchestrator/vm_retire.py` | MI-22
- `src/agent_runner/modes/__init__.py` | none - docstring only
- `src/agent_runner/modes/executors.py` | none - forwards outcome to hub (maps the hub's refusals)
- `src/agent_runner/modes/drivers.py` | MI-25, MI-26, MI-27
- `src/agent_runner/modes/op_prechecks.py` | MI-28
- `src/agent_runner/modes/quote.py` | MI-28
- `src/agent_runner/modes/session_request.py` | none - formats hub's modes
- `src/agent_runner/modes/reconcile.py` | MI-25, MI-29
- `src/agent_runner/modes/state.py` | MI-29
- `src/agent_runner/rules/__init__.py` | none - empty file
- `src/agent_runner/rules/session_request.py` | MI-30, MI-34
- `src/agent_runner/reviews/__init__.py` | none - empty file
- `src/agent_runner/reviews/criteria.py` | MI-33
- `src/agent_runner/reviews/executors.py` | MI-33
- `src/agent_runner/reviews/op_prechecks.py` | MI-33
- `src/agent_runner/reviews/store.py` | MI-33
- `src/agent_runner/session_api/__init__.py` | none - docstring only
- `src/agent_runner/session_api/journal.py` | AS-03
- `src/agent_runner/install/__init__.py` | none - docstring only
- `src/agent_runner/install/admin.py` | none - fixed administrator script
- `src/agent_runner/install/build.py` | none - release build tool (runs at the release operator, not in the daemon)
- `src/agent_runner/install/daemons.py` | MI-36
- `src/agent_runner/install/hosttools.py` | MI-39
- `src/agent_runner/install/layout.py` | none - path constants only
- `src/agent_runner/install/owner.py` | MI-38
- `src/agent_runner/install/preflight.py` | MI-37
- `src/agent_runner/install/release_keys.py` | none - trust anchor list (zero trust, stays)
- `src/agent_runner/install/release.py` | none - signature and manifest checks (`FEED_MAX_DAYS` is part of the signed-feed check, zero trust)
- `src/agent_runner/install/state.py` | MI-35
- `src/agent_runner/install/runnerctl.py` | MI-35, MI-38
- `src/agent_runner/install/root.py` | MI-36, MI-38
- `src/agent_runner/install/system.py` | none - host calls (`RUN_TIMEOUT_S`, `FETCH_TIMEOUT_S` are transport)
- `src/agent_runner/install/update.py` | MI-35
- `src/agent_runner/doctor/__init__.py` | none - empty file
- `src/agent_runner/doctor/checks.py` | MI-40, MI-41, RV-05
- `src/agent_runner/doctor/cli.py` | MI-40, MI-41
- `src/agent_runner/doctor/storage.py` | MI-40
- `src/agent_runner/selfcheck/__init__.py` | none - docstring only
- `src/agent_runner/selfcheck/check.py` | MI-42
- `src/agent_runner/selfcheck/tasks.py` | MI-42
- `src/agent_runner/profiles/__init__.py` | none - empty file
- `src/agent_runner/profiles/model.py` | MI-32
- `src/agent_runner/profiles/check.py` | MI-32
- `src/agent_runner/profiles/reconcile.py` | MI-31
- `src/agent_runner/profiles/session_request.py` | MI-34
- `src/agent_runner/profiles/state.py` | MI-31

## Items

### MI-01  Size of every new session VM is a device setting
- where: `src/agent_runner/config.py` `_INTEGERS` (142-144), `load_config` (444-446); used in `vm/pool.py` (199-201), `vm/cli.py` (151-153), `vm/capacity.py` (162-177), `billing/meter.py` (99-116), `enroll/org.py` (332), `enroll/platform.py` (152)
- names: `agent_runner.config:_INTEGERS`, `agent_runner.config:Config.vm_cpus`, `agent_runner.config:Config.vm_memory_mib`, `agent_runner.config:Config.vm_disk_gib`
- kind: choose, local-state, fallback
- decides: The CPUs, memory and disk of every new workgroup VM (`VM_CPUS` 4, `VM_MEMORY_MIB` 8192, `VM_DISK_GIB` 20, or whatever the device's `runner.env` says).
- inputs: `AGENT_RUNNER_VM_CPUS`, `AGENT_RUNNER_VM_MEMORY_MIB`, `AGENT_RUNNER_VM_DISK_GIB` or the defaults in the code.
- hub knows today: The outcome only indirectly (capacity is reported at enrollment and in metrics); no hub field that sets the size was found (use sites outside this group were only located by search, not read).
- two devices differ: The same session gets a different machine depending on where it lands, slot counts and billed disk differ, and a release that changes the default changes devices one by one.
- verdict: moves
- why: The hub should send the VM size with the order to create or assign a VM (or in the desired state); the device only refuses loudly when its hardware cannot carry it.
- since ADR-1085 (2026-12-14, rule E-84): the hub sends the cores of a new session VM with each placement (`vm_cpus`, the workgroup's `session_vm_cpus`, 4 for every existing workgroup), and memory is 2048 MiB and disk 15 GiB per core (in place of `VM_DISK_GIB` 20).
  The device keeps only `VM_POOL_CPUS` (default 4) for the session pool and the golden image, which replaces `VM_CPUS` and `VM_MEMORY_MIB`; an old pair is translated when it is a size of a class table, otherwise the pool has 4 cores and the runner warns at every start (`runner.config_size_replaced`).
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.vm_size` `{cpus, memory_mib, disk_gib}` (`hub.device_decision`, the RAM and disk of the device's class); `VM_POOL_CPUS`, `VM_CPUS` and `VM_MEMORY_MIB` are not read (`config.MOVED_TO_HUB`) and no fallback size is left on the device.
- adr538: none
- risk: high

### MI-02  Host reserve and load thresholds that admit work on the device
- where: `src/agent_runner/config.py` `_OPTIONAL_INTEGERS` (183-188), `_INTEGERS` (146-148), `VM_DISK_FREE_MIN_MIB_DEFAULT` (132); used in `admission.py` (588), `vm/tasks.py` (127-129), `vm/pool.py` (186, 203, 422), `workvm/service.py` (666, 693), `metrics/sampler.py` (151)
- names: `agent_runner.config:Config.memory_reserve_mib`, `agent_runner.config:Config.cpu_load_max_percent`, `agent_runner.config:Config.vm_load_max_percent`, `agent_runner.config:Config.vm_disk_free_min_mib`, `agent_runner.config:VM_DISK_FREE_MIN_MIB_DEFAULT`
- kind: threshold, measure-decide, admit, local-state
- decides: How much memory the host keeps, how busy the cores may be, and up to which load and free disk a running VM takes one more session.
- inputs: `MEMORY_RESERVE_MIB` (empty: rule in the code), `CPU_LOAD_MAX_PERCENT` (empty: 1-2 cores free), `VM_LOAD_MAX_PERCENT` (85), `VM_DISK_FREE_MIN_MIB` (5120), and the device's own measurements.
- hub knows today: The outcome (capacity, `capacity_low`, metrics); not the thresholds.
  Placement at the hub was not read in this group.
- two devices differ: One device refuses or queues work another of the same hardware would take, so placement and waiting times differ and the hub cannot predict them.
- verdict: moves
- why: The hub should own the thresholds and send them (device record or desired state) and decide placement from the measurements the device reports; a last-line refusal when the hypervisor cannot start a VM stays on the device.
- adr538: none
- risk: high

### MI-03  Idle and lost timeouts that pause, stop or release work
- where: `src/agent_runner/config.py` `_INTEGERS` (149-153, 173, 176, 178); used in `prompts/deliver.py` (1103), `subagents/controller.py` (951), `vm/lifecycle.py` (1465, 1646), `vm/pool.py` (188, 204), `workvm/service.py` (137, 707, 713), `mac/service.py` (135, 137)
- names: `agent_runner.config:Config.session_idle_seconds`, `agent_runner.config:Config.vm_idle_seconds`, `agent_runner.config:Config.workvm_idle_seconds`, `agent_runner.config:Config.workvm_keep_stopped_seconds`, `agent_runner.config:Config.browser_idle_seconds`, `agent_runner.config:Config.mac_idle_seconds`, `agent_runner.config:Config.mac_lost_seconds`
- kind: threshold, schedule, local-state
- decides: After how long an idle session is suspended, an idle VM stopped, an idle work VM stopped and a stopped one deleted, a browser torn down, and a dedicated Mac released or declared lost.
- inputs: `SESSION_IDLE_SECONDS` (1800), `VM_IDLE_SECONDS` (1800), `WORKVM_IDLE_SECONDS` (600), `WORKVM_KEEP_STOPPED_SECONDS` (86400), `BROWSER_IDLE_SECONDS` (600), `MAC_IDLE_SECONDS` (3600), `MAC_LOST_SECONDS` (300), and the device's clock.
- hub knows today: The outcome (state changes reported afterwards); nothing of the timeouts.
- two devices differ: A work VM with unsaved files is deleted after a day on one device and kept a month on another; sessions pause at different times; the session rules promise fixed figures (30 minutes, 10 minutes) that a device setting can silently break.
- verdict: moves
- why: The hub should send the timeouts (or the suspend, stop and delete orders themselves) from the idle times the device reports; the device carries them out.
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle`; the seven settings are not read.
- adr538: none
- risk: high

### MI-04  How long a request waits in the device's queue
- where: `src/agent_runner/config.py` `_INTEGERS` (156, 177); used in `workvm/service.py` (708), `mac/service.py` (136)
- names: `agent_runner.config:Config.workvm_queue_seconds`, `agent_runner.config:Config.mac_queue_seconds`
- kind: threshold, admit
- decides: After how many seconds a `workvm.request` or `mac.request` that found no room fails instead of waiting.
- inputs: `WORKVM_QUEUE_SECONDS` (900), `MAC_QUEUE_SECONDS` (3600).
- hub knows today: The outcome (the operation's failure); not the limit.
- two devices differ: The same request fails after 15 minutes on one device and waits a day on another.
- verdict: moves
- why: The hub should own the queue and its deadline (it knows all devices and could place the request elsewhere); the device answers only "room now or not".
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.queue`; the two settings are not read.
- adr538: none
- risk: medium

### MI-05  Size of the warm pools
- where: `src/agent_runner/config.py` `POOL_SIZE` (39), `Config.pool_size` (365), `_INTEGERS` `WORKVM_POOL_SIZE` (154), `TEST_POOL_EMPTY` (407-409); used in `vm/pool.py` (189-202, 635, 655), `vm/lifecycle.py` (1608), `workvm/service.py` (711), `workvm/manager.py` (333, 1873-1982), `lifecycle.py` (120)
- names: `agent_runner.config:POOL_SIZE`, `agent_runner.config:Config.pool_size`, `agent_runner.config:Config.workvm_pool_size`, `agent_runner.config:Config.test_pool_empty`
- kind: choose, schedule, local-state
- decides: How many ready session VMs (fixed 1) and ready work VMs (0-16, default 1) the device keeps prepared without an order.
- inputs: the constant `POOL_SIZE`, `WORKVM_POOL_SIZE`, `TEST_POOL_EMPTY` (test mode only).
- since ADR-1824 (2026-12-19): the hub's `warm_pool` of the device state keeps both pools empty while the switch `warm_vm_pool` is off.
- hub knows today: The outcome (`pool_ready` in the capacity report).
- two devices differ: Start times and held memory differ per device; the device spends resources on VMs nobody ordered.
- verdict: moves
- why: The hub should order pool VMs like any other VM (it knows the demand of all devices); the device only builds and holds what is ordered.
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.pool` `{session, workvm}`; `POOL_SIZE`, `WORKVM_POOL_SIZE` and `TEST_POOL_EMPTY` are gone from the device.
- adr538: none
- risk: medium

### MI-06  Largest work VM and disk quota of work VMs
- where: `src/agent_runner/config.py` `_workvm` (542-544), `WORKVM_SIZES` (193), `_INTEGERS` `WORKVM_DISK_QUOTA_GIB` (155); used in `workvm/service.py` (706, 712)
- names: `agent_runner.config:Config.workvm_max_size`, `agent_runner.config:WORKVM_SIZES`
- kind: admit, threshold, local-state
- decides: Which work VM sizes the device accepts (`standard`, `large`, `xlarge`; default up to `large`) and how much disk all work VMs may hold together (0 = no quota).
- inputs: `WORKVM_MAX_SIZE`, `WORKVM_DISK_QUOTA_GIB`.
- hub knows today: The outcome of a refused request; not the limits (not verified in `src/agent_hub`).
- two devices differ: A script that declares `xlarge` runs on one device and is refused or shrunk on another.
- verdict: moves
- why: The hub should know each device's allowed sizes and quota (set centrally per device) and place the request on a device that fits; the device reports its hardware and refuses only what physically cannot start.
- since ADR-1085 (2026-12-14, rule E-84): the cap is `WORKVM_MAX_CPUS`, a number of cores (default 8, the former `large`), in place of `WORKVM_MAX_SIZE`; it is still a device setting.
- since #1855 (2026-12-19): no disk quota of the work VMs; `WORKVM_DISK_QUOTA_GIB` is retired and ignored, and the hub alone allocates the measured disk.
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.workvm.max_size`; `WORKVM_MAX_CPUS` and the former `WORKVM_MAX_SIZE` are not read.
- adr538: none
- risk: high

### MI-07  Checkpoint interval and size limits of the context checkpoints
- where: `src/agent_runner/config.py` `_INTEGERS` (162-166); used in `contexts/env.py` (111-115)
- names: `agent_runner.config:Config.context_interval_seconds`, `agent_runner.config:Config.context_cache_mib`, `agent_runner.config:Config.context_workspace_mib`, `agent_runner.config:Config.context_transcript_mib`, `agent_runner.config:Config.context_wait_seconds`
- kind: schedule, threshold, local-state
- decides: How often a working session is checkpointed, above which size a transcript cannot be saved (no workspace is saved at any size since the ADR-072 addendum of 2026-12-12: the workspace limit only bounds an older guest's export and decides whether its unsaved files are counted;
  until then it decided above which size a workspace was left out), how large the local cache is, and how long a restore waits for the final checkpoint.
- inputs: `CONTEXT_INTERVAL_SECONDS` (600), `CONTEXT_CACHE_MIB` (20480), `CONTEXT_WORKSPACE_MIB` (4096), `CONTEXT_TRANSCRIPT_MIB` (4096), `CONTEXT_WAIT_SECONDS` (180).
- hub knows today: The outcome (checkpoints stored at the hub, audits of a skipped one); not the limits.
- two devices differ: An older guest's unsaved files are counted on one device and not counted on another (no workspace is stored on either since 2026-12-12; before, a session's workspace survived a VM switch on one device and was left out on another); a restore gives up at different times.
- verdict: moves
- why: The hub should send the interval and the size limits (they decide what work survives); the cache cap may stay as a pure disk bound of the device.
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.context` `{interval_s, workspace_mib, transcript_mib, wait_s}`; `CONTEXT_CACHE_MIB` stays a bound of the device's own disk (`not-decisions.json`, reason `bound`).
- adr538: none (P7 seals checkpoints but does not move these limits)
- risk: high

### MI-08  Log size, live-picture bandwidth and the search URL of the browser
- where: `src/agent_runner/config.py` `_INTEGERS` (160, 174), `_search_url` (680); used in `workvm/service.py` (112, 137, 145, 195), `mac/service.py` (83)
- names: `agent_runner.config:Config.log_max_mib`, `agent_runner.config:Config.browser_live_max_kbps`, `agent_runner.config:Config.browser_search_url`
- kind: threshold, choose, local-state
- decides: How many bytes of a test or job log are kept, the bandwidth cap of the live browser picture, and whether and with which search engine `browser_navigate {query}` works.
- inputs: `LOG_MAX_MIB` (256), `BROWSER_LIVE_MAX_KBPS` (3000), `BROWSER_SEARCH_URL` (empty = off).
- hub knows today: nothing.
- two devices differ: The same tool call searches on one device and is switched off on another; logs are cut at different lengths.
- verdict: moves
- why: These are product settings; the hub should send them with the operation or in the desired state.
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.log_max_mib` and `decisions.browser` `{live_max_kbps, search_url}`.
- adr538: none
- risk: medium

### MI-09  Model catalogue as a file of the device
- where: `src/agent_runner/config.py` `load_config` (456); used in `sessions/service.py` (434), `login/requests.py` (527)
- names: `agent_runner.config:Config.model_catalog`
- kind: choose, local-state, fallback
- decides: Which model catalogue the device uses: the file named in `MODEL_CATALOG`, else the packaged default.
- inputs: `AGENT_RUNNER_MODEL_CATALOG` and the file's content.
- hub knows today: Not verified; the use sites are outside this group and were only located by search.
- two devices differ: Which models a session may use, and under which IDs, depends on the device and its release.
- verdict: moves
- why: The catalogue is central product data; the hub (from P3 the central model relay) should be its only source.
- adr538: P3 (the relay picks the access; the catalogue file itself is not named in section 6, so it needs to be added)
- risk: high

### MI-10  Defaults that follow the device kind (`LOGIN_AUTOMATION`, `GUEST_OPERATOR_ROOT`, `LOGIN_SANDBOX`)
- where: `src/agent_runner/config.py` `load_config` (431-439); `src/agent_runner/cli.py` `CommandContext.config` (89-103), `_cmd_service_install` (166); used in `vm/pool.py` (193, 205), `login/profile.py` (106)
- names: `agent_runner.config:load_config`, `agent_runner.config:Config.login_automation`, `agent_runner.config:Config.guest_operator_root`, `agent_runner.config:Config.login_sandbox`, `agent_runner.cli:CommandContext.config`
- kind: fallback, choose, local-state
- decides: Whether the runner account gets root in the guest VMs and whether the mailbox automation runs, by default `on` for a platform device and `off` otherwise, each overridable in the device's environment.
- inputs: The device kind in the local `device.json`, and the three variables.
- hub knows today: The device kind (it certified it); not the overrides.
- two devices differ: Operator root in the guests is a rights difference between devices that only the device's own file decides.
- verdict: moves
- why: The hub should state per device whether guests get operator root (it knows the kind); the two login settings `LOGIN_AUTOMATION` and `LOGIN_SANDBOX` are removed with the strip instead of moved.
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.guest_operator_root` per device (on for platform devices, off for an organisation's, an override per device); no install profile writes it.
  `LOGIN_AUTOMATION` and `LOGIN_SANDBOX` stay for ADR-538 P6.
- adr538: P6 for `LOGIN_AUTOMATION` and `LOGIN_SANDBOX`; none for `GUEST_OPERATOR_ROOT` (ADR-538 keeps it on the device)
- risk: high

### MI-11  Credential settings and their access lists
- where: `src/agent_runner/config.py` `load_config` (417-430, 458-478, 493-496), `_operator_github` (819), `_URL_DEFAULTS` (194), `_usd_micro` (760); listed in `doctor/checks.py` `CREDENTIAL_SETTINGS` (168)
- names: `agent_runner.config:Config.openrouter_key_file`, `agent_runner.config:Config.openrouter_management_key_file`, `agent_runner.config:Config.dfx_key_max_headroom_micro_usd`, `agent_runner.config:Config.dfx_key_max_per_org`, `agent_runner.config:Config.dfx_key_max_keys`, `agent_runner.config:Config.dfx_key_max_usd_per_day`,
  `agent_runner.config:Config.operator_github_token_file`, `agent_runner.config:Config.operator_github_users`, `agent_runner.config:Config.operator_github_org`, `agent_runner.config:Config.login_argv`, `agent_runner.config:Config.subscription_login_argv`, `agent_runner.config:Config.claude_token_url`,
  `agent_runner.config:Config.claude_oauth_client_id`, `agent_runner.config:Config.anthropic_usage_url`, `agent_runner.config:Config.github_client_id`, `agent_runner.config:Config.github_oauth_client_id`, `agent_runner.config:Config.github_app_slug`, `agent_runner.config:Config.github_api_url`, `agent_runner.config:Config.github_web_url`, `agent_runner.config:Config.model_upstream_anthropic`,
  `agent_runner.config:Config.model_upstream_openrouter`, `agent_runner.config:Config.mac_mdm_command`
- kind: choose, admit, threshold, local-state
- decides: Which provider endpoints and credentials the device uses, which organizations and users may use the operator's GitHub token, and the spend caps of DFX keys (5 USD headroom, 50 per organization, 1000 keys, 500 USD per day).
- inputs: The 22 `AGENT_RUNNER_*` variables behind the names above (the two of the operator's token files are ignored since 2026-12-27).
- hub knows today: nothing of the values; ADR-538 section 6 lists them all as future settings of the central executor.
- two devices differ: Spend caps, allowed organizations and provider endpoints differ per device, so cost and rights depend on the device.
- verdict: removed
- why: ADR-538 section 6 refuses every one of them with `config_invalid` after the strip; they become settings of the central executor.
- adr538: P2-P4 move the functions, P6 refuses the settings
- risk: high

### MI-12  Who may ask this device for a DFU restore of a Mac
- where: `src/agent_runner/config.py` `load_config` (512), `_user_ids` (863); used in `mac/requests.py` (35)
- names: `agent_runner.config:Config.mac_operators`
- kind: admit, policy-check, local-state
- decides: Which users may send the device request `mac.restore`.
- inputs: `AGENT_RUNNER_MAC_OPERATORS`, a list of user IDs in the device's environment.
- hub knows today: nothing; it routes the device request and audits it.
  (The platform role `operator` exists in the platform log and `profiling/requests.py` already uses it.)
- two devices differ: A person may restore a box through one device and not through another; a person who left stays allowed until someone edits the file on the device.
- verdict: moves
- why: The right belongs to a role in the verified platform log (as `process.profile` does it), decided centrally; the device may still verify that role in the log (zero trust) but holds no list of its own.
- adr538: none (`MAC_OPERATORS` is not in the refused list of section 6)
- risk: high

### MI-13  Settings that are the device's own paths, identity bootstrap and test switches
- where: `src/agent_runner/config.py` `load_config` (406-411, 441, 451, 455, 486), `_workvm` (539-541), `_INTEGERS` `WORKVM_SSH_PORT_BASE` (158), `_OPTIONAL_INTEGERS` `STORE_CONNECTIONS` (191), `RETIRED_NAMES` (42), `REMOVED_CAPACITY_SETTINGS` (123); used in `store/pool.py` (44-94), `workvm/service.py` (667, 709, 716), `metrics/sampler.py` (251)
- names: `agent_runner.config:Config.home`, `agent_runner.config:Config.hub_url`, `agent_runner.config:Config.platform_root_key`, `agent_runner.config:Config.textfile_dir`, `agent_runner.config:Config.vm_prefix`, `agent_runner.config:Config.workvm_ssh_port_base`, `agent_runner.config:Config.store_connections`, `agent_runner.config:Config.test_mode`, `agent_runner.config:Config.workvm_slots_self`
- kind: local-state
- decides: Where the device keeps its data, which hub and root key it trusts, its Lima name prefix, its SSH port range, its store pool size, and whether test mode relaxes the URL and slot checks.
- inputs: `HOME`, `HUB_URL`, `PLATFORM_ROOT_KEY`, `TEXTFILE_DIR`, `VM_PREFIX`, `WORKVM_SSH_PORT_BASE`, `STORE_CONNECTIONS`, `TEST_MODE`, `WORKVM_SLOTS_SELF`; the retired names `POOL_SIZE`, `WORKVM_SLOTS`, `WORKVM_MAX_PER_TASK`, `WORKVM_MAX_PER_ORG`, `WORKVM_MAX_PER_OWNER`, `SESSIONS_PER_VM`, `MAX_VMS` are accepted and ignored.
- hub knows today: The hub URL and root key by definition; the rest nothing.
- two devices differ: Only local layout differs; `TEST_MODE` on a production device weakens the transport checks (the doctor warns `test_mode_on`).
- verdict: stays
- why: These name the device's own file system, ports and processes and the trust anchor it needs to reach and verify the hub at all; no hub decision can replace them.
- adr538: none
- risk: low

### MI-14  Which golden and work image source the device builds from
- where: `src/agent_runner/config.py` `load_config` (482-484), `_workvm` (545); used in `vm/cli.py` (144, 219), `workvm/service.py` (751, 772), `workvm/cli.py` (686, 710), `install/runnerctl.py` (36)
- names: `agent_runner.config:Config.golden_template`, `agent_runner.config:Config.workvm_template`
- kind: choose, local-state, fallback
- decides: Which template file (and so which pinned versions) the golden image and the work image of this device are built from: the configured path, else the packaged one.
- inputs: `GOLDEN_TEMPLATE`, `WORKVM_TEMPLATE`, and the files installed on the device.
- hub knows today: The outcome (golden version and guest version are reported); it does not order a version (not verified in `src/agent_hub`).
- two devices differ: Devices run different guests and tool versions for the same task until each rebuilt on its own schedule.
- verdict: moves
- why: The hub should name the image version (digest of the source) each device must run; the device builds it from its installed, signature-checked sources and reports.
  See MI-36.
- WP-02 (moved from WP-00 by Review 1 of #1966): `GOLDEN_TEMPLATE` and `WORKVM_TEMPLATE` are paths the installer (`install/runnerctl.py`) and the release update (`scripts/release/runner_update.py`) write into every device's environment, so refusing them would stop every daemon; the version decision moves with WP-02, which names the image version (the contract declares `decisions.image` for it).
- adr538: none
- risk: medium

### MI-15  Open-file limit of the daemon
- where: `src/agent_runner/files.py` `need` (67), `limit_for` (72), `raise_limit` (103), `start` (126), `Watch.check` (171)
- names: `agent_runner.files:need`, `agent_runner.files:limit_for`, `agent_runner.files:raise_limit`, `agent_runner.files:Watch`, `agent_runner.files:BASE_FILES`, `agent_runner.files:FILES_PER_VM`, `agent_runner.files:RESERVE_FACTOR`, `agent_runner.files:FLOOR`, `agent_runner.files:ALERT_SHARE`, `agent_runner.files:REARM_SHARE`, `agent_runner.files:CHECK_S`
- kind: estimate, measure-decide, threshold
- decides: How many open files the daemon asks the system for, and when it writes the 70 % alarm.
- inputs: The host's memory, the store pool size, the process's own descriptors.
- hub knows today: nothing (the alarm is a log line; the limit is stored locally for the doctor).
- two devices differ: Nothing beyond the device itself.
- verdict: stays
- why: Only the process can set its own resource limit and count its own descriptors; it changes no placement.
- adr538: none
- risk: low

### MI-16  Verification of inbound events and the device's own stop of an organization
- where: `src/agent_runner/inbox/pull.py` `Inbox._check` (266), `Inbox._refresh_log` (236), `Inbox._verify` (318), `Inbox.remember` (230), `Inbox._page` (175), `Inbox._note`
- names: `agent_runner.inbox.pull:Inbox._check`, `agent_runner.inbox.pull:Inbox._check_event`, `agent_runner.inbox.pull:Inbox._refresh_log`, `agent_runner.inbox.pull:Inbox._verify`, `agent_runner.inbox.pull:Inbox.remember`, `agent_runner.inbox.pull:MAX_SEEN`
- kind: policy-check, admit, local-state
- decides: Whether an event of the hub is accepted, rejected (audited, cursor advances), held (key not here yet), skipped (`key_missing`: an epoch before the device's assignment) or whether the whole organization is stopped on this device (`log_fork`), and whether the wraps are asked for again for a missing key.
- inputs: The event, the device's verified platform and organization logs, its held scope keys, and an in-memory set of handled event IDs (cleared at 100 000 and at every restart).
  For the wraps request, the in-memory memo `Inbox.missing` of slots whose key a finished wraps refresh missed, with the `generation` (moved by the hub's `wraps` and `reconcile` hints, a reconnect and a stored key) and the verified log heads `asked` that refresh began at (bounded by `MAX_SEEN`, cleared at every restart).
- hub knows today: The outcome of a rejection and of a stop (audit `runner.inbound_rejected`, alert `log_fork`); not a held or skipped event (log lines only).
- two devices differ: An event skipped for a missing key is consumed by one device and dropped by another; a stopped organization runs on other devices but not here until a person clears the marker (MI-41).
- verdict: stays
- why: This is the cryptographic check that protects the device from the hub (zero trust): only the device can verify signatures and rights against its own verified log before it acts.
  The held and skipped cases should be reported to the hub, not only logged.
  The pull period, page size and round bound are transport mechanics.
  The memo of missing slots (`Inbox.missing`, `generation`, `asked`) is local state (ADR-820 section 2) of reaching the hub: it decides only whether the wraps are asked for again, from the hub's hints and the verified log, so it stays as well.
- adr538: P7 (the runner drops its organization and workgroup keys, so decryption and the key cases leave; the header and log checks stay)
- risk: medium

### MI-17  Pings the device creates itself
- where: `src/agent_runner/pings/op_finished.py` `notify` (16); `src/agent_runner/pings/subagent_finished.py` `notify` (13); `src/agent_runner/pings/send.py` `Pinger.deliver` (123), `Pinger.flush` (147), `stable_ping_id` (49)
- names: `agent_runner.pings.op_finished:notify`, `agent_runner.pings.subagent_finished:notify`, `agent_runner.pings.send:Pinger.deliver`, `agent_runner.pings.send:Pinger.flush`, `agent_runner.pings.send:SENDABLE`, `agent_runner.pings.send:KEEP_AFTER_END_S`
- kind: local-state, schedule
- decides: That a session is told "operation finished" or "subagent finished", with a ping that exists only in `runner.ping` of this device, and when an unsent ping is retried or dropped (an hour after the session ended).
- inputs: The device's own operation and subagent records, the session state, whether the VM runs.
- hub knows today: The outcome (audit `ping.delivered`); `src/agent_hub/outbox/handlers_audit.py` says these two kinds have no `session_ping` row, although the hub itself emits the signals `operation.finished` (`src/agent_hub/operations/steps.py`) and `subagent.finished` (`src/agent_hub/operations/outbox.py`).
- two devices differ: An undelivered ping is lost when the session continues on another device, because only the first device knew it.
- verdict: moves
- why: The hub already knows both events; it should create the durable `session_ping` row for all three kinds, and the device only delivers what the hub lists (as it does for `whiteboard.entry`).
- adr538: none
- risk: medium

### MI-18  Who may profile a process of the device
- where: `src/agent_runner/profiling/requests.py` `is_operator` (82), `_capture`
- names: `agent_runner.profiling.requests:is_operator`, `agent_runner.profiling.requests:CAPTURES`, `agent_runner.profiling.requests:TARGETS`
- kind: policy-check, admit
- decides: Whether a `process.profile` request is served: only the request of a user with the platform role `operator` in the verified platform log, signed by the user itself or by the user's agent with full access (ADR-5431: the verified log of the user's private organization certifies the agent, its kind of access and the keys of the request), and only one capture per target at a time.
- inputs: The requester, its keys and the user of the device request, the verified platform log, the verified log of the user's private organization, the in-memory capture table.
- hub knows today: The hub routes and audits the device request (who, kind, state); whether it checks the role as well was not read.
- two devices differ: A device with an older copy of the platform log refuses a new operator for a short time; no lasting difference.
- verdict: stays
- why: A profile reads the memory layout of the device's own processes as root; the device checks the role in its verified log to protect itself from a hub that forwards a request it should not (zero trust).
  The limits come from the shared contract.
- adr538: none
- risk: low

### MI-19  When and what the device prunes from its store
- where: `src/agent_runner/retention/tasks.py` `run_retention` (57), `prune_all` (42), `PRUNERS` (29)
- names: `agent_runner.retention.tasks:INTERVAL_S`, `agent_runner.retention.tasks:PRUNERS`, `agent_runner.retention.tasks:prune_all`, `agent_runner.prompts.retention:RETAIN_S`
- kind: schedule, threshold
- decides: every 10 minutes the device runs its four pruners in batches, and prompt events whose delivery is final for a day are deleted (their delivery rows stay).
- inputs: The device's clock and its own rows.
- hub knows today: nothing.
- two devices differ: Mostly invisible; the one-hour outbox window bounds how long a subagent result can still be read locally, and the seven days bound a prepared merge.
- verdict: stays
- why: bounding its own disk is the device's job.
  The periods that limit a function are not in this item: the outbox hour is CT-28, the seven days of a merge preparation GB-03 (removed with P4), the 30 days of a git tree CT-24 (removed with P4).
  The prompt-event day limits no function: the delivery row stays and a later routing answers the final state.
  Reworded by Review 2.
- adr538: none (P4 removes the merge preparation from the runner)
- risk: low

### MI-20  Whether a session may become the hosted orchestrator on this device
- where: `src/agent_runner/orchestrator/work.py` `fit` (111), `_shape` (92), `_org` (100), `org_reason` (106), `keys` (147), `handover` (207), `_verified` (230)
- names: `agent_runner.orchestrator.work:fit`, `agent_runner.orchestrator.work:_shape`, `agent_runner.orchestrator.work:_org`, `agent_runner.orchestrator.work:org_reason`, `agent_runner.orchestrator.work:keys`, `agent_runner.orchestrator.work:handover`, `agent_runner.orchestrator.work:_verified`
- kind: admit, policy-check
- decides: Whether the device draws and signs orchestrator keys and passes the handover: only for a running main session on a platform device, in a private organization whose owner is its only active user, with a handover signed by the task owner's key from the verified log.
- inputs: The hub's `orchestrators` item, the device's session and VM rows, the verified organization log, the device kind.
- hub knows today: The outcome when a pairing is registered or not; a skip or refusal and its reason are log lines only (`orchestrator_skipped`, `handover_refused`).
  The hub lists the items and so decides first which session is a candidate.
- two devices differ: A device with an older log copy skips a session another would accept; the user sees an orchestrator that never becomes ready without a reason at the hub.
- verdict: stays
- why: The device signs the key registration with its device key and hands a person's sealed handover into a VM; it must verify what it vouches for against its own verified log (zero trust, the module says "the hub is untrusted").
  The reason of a skip should be reported to the hub.
  The rule `private_refusal` it reaches through `orchestrator/work.py` is RV-03 (moves, Review 2).
- adr538: P4 (the orchestrator's state moves) and P7 touch the area; the check itself is not moved
- risk: medium

### MI-22  Saving and restoring the orchestrator's state across a VM switch
- where: `src/agent_runner/orchestrator/moves.py` `step` (268), `save` (177), `restore` (190), `measure` (243), `restore_ordered` (280), `_newest_cred` (97), `vouches` (304); `src/agent_runner/orchestrator/vm_retire.py` `flush` (41), `pause` (60), `checkpoints` (70)
- names: `agent_runner.orchestrator.moves:step`, `agent_runner.orchestrator.moves:save`, `agent_runner.orchestrator.moves:restore`, `agent_runner.orchestrator.moves:measure`, `agent_runner.orchestrator.moves:restore_ordered`, `agent_runner.orchestrator.moves:_newest_cred`, `agent_runner.orchestrator.moves:vouches`, `agent_runner.orchestrator.vm_retire:flush`,
  `agent_runner.orchestrator.vm_retire:pause`, `agent_runner.orchestrator.vm_retire:checkpoints`
- kind: local-state, choose, measure-decide
- decides: When the claimed orchestrator's keys are read from a guest and kept, under which credential key epoch (the newest the device holds), what the claim in the session's VM measures and when a change of it is reported to the hub, that a session with a handed-over orchestrator whose state is not kept is never moved by a VM switch (the binding hold),
  and that a paused orchestrator session without a checkpoint may still be moved by the golden switch because its state is kept here.
  The moment of the restore into another VM is no longer the device's choice: the hub orders it and the runner carries it out (`restore_ordered`).
- inputs: `runner.orchestrator`, `runner.orchestrator_state`, the session's current VM, the held `cred` scope keys, the hub's step `restore`.
- hub knows today: the claim the device measures and reports (`hub.agent.vm_claim`, outbox item `orchestrator_claim`), and that it orders the restore (`orchestrators` step `restore`); the kept state itself stays on the device ("never the hub: the row stays on this device").
- two devices differ: The state exists on one device only, so a session that continues on another device loses its orchestrator and needs a new approval; the vouching changes which sessions a golden switch moves.
- verdict: moves
- why: ADR-538 section 2 already moves it: the guest seals its state to the central executor, which opens it for the new VM; the runner only stores ciphertext and carries it.
- adr538: P4
- risk: high

### MI-23  Limits of the orchestrator relay
- where: `src/agent_runner/orchestrator/journal.py` `Relays._answer` (174), `forward` (222), `Relays.spawn` (144)
- names: `agent_runner.orchestrator.journal:MAX_RELAYS_PER_SESSION`, `agent_runner.orchestrator.journal:MAX_BODY`, `agent_runner.orchestrator.journal:MAX_RESPONSE`, `agent_runner.orchestrator.journal:PENDING_MEMORY`, `agent_runner.orchestrator.journal:ANSWER_ATTEMPTS`
- kind: admit, threshold, retry-policy
- decides: That at most 16 relays of one session run at once (more are refused), bodies above 2 MiB and answers above 8 MiB are refused, and an answer to the guest is tried three times.
- inputs: In-memory counters of the daemon.
- hub knows today: nothing of a refusal (`relay_refused reason=busy` is a log line).
- two devices differ: Only when the constants change between releases.
- verdict: stays
- why: these bound the device's memory and sockets while it carries bytes (transport mechanics).
  The 16 counts relays in flight for one session, each holding up to 2 MiB of body and 8 MiB of answer, with no time window: it is no rate limit; the hub rate-limits its own routes.
  The refusal `busy` should be reported to the hub as an event (reporting, not a decision).
  Reworded by Review 2.
- adr538: none
- risk: low

### MI-24  Local life cycle of an orchestrator pairing
- where: `src/agent_runner/orchestrator/work.py` `sweep` (289), `revoked` (280); `src/agent_runner/orchestrator/store.py` `forget` (71), `session_ids` (79), `RELAYING` (15)
- names: `agent_runner.orchestrator.work:sweep`, `agent_runner.orchestrator.work:revoked`, `agent_runner.orchestrator.store:forget`, `agent_runner.orchestrator.store:session_ids`, `agent_runner.orchestrator.store:RELAYING`
- kind: local-state, schedule
- decides: That a session with an orchestrator row of any state is never suspended when idle and never checkpointed (a due checkpoint is cleared), and when the row and the guest's orchestrator are ended (session ended, or the hub listed `revoked`).
- inputs: `runner.orchestrator`, the local session state, the hub's `revoked` item.
- hub knows today: The pairing and its revocation (it lists them); not that the device exempts the session from idle suspend and checkpoints.
- two devices differ: The exemption follows the device's row, not the hub's pairing; a device without the row (after a move) suspends and checkpoints the session like any other.
- verdict: moves
- why: "Never suspend, never checkpoint" is a property of the session that the hub should send with it (it knows the pairing); the device carries it out.
  Ending the guest's orchestrator on the hub's `revoked` item is carrying out and stays.
- adr538: P4 (the state leaves the runner; the suspend and checkpoint exemption is not named there)
- risk: medium

### MI-45  How long a parked orchestrator and its kept state wait for the next main session
- where: `src/agent_runner/orchestrator/work.py` `TAKEOVER_SECONDS` (74), `sweep` (314); `src/agent_runner/orchestrator/moves.py` `_adoptable` (233), `adopt` (249); line numbers of `develop` fdbfe1d
- names: `agent_runner.orchestrator.work:TAKEOVER_SECONDS` (listed in `tests/platform/runner_decisions/WP-13.json`, `ceiling` 4)
- kind: threshold, schedule, local-state
- decides: How long the orchestrator row and the kept sealed state of an ended main session stay on the device (30 days): `work.sweep` keeps them that long, then ends the guest's orchestrator and forgets the row; `moves._adoptable` hands the state over to the next main session of the same task and owner only within that time (ADR-940 section 7).
- inputs: the session's `ended_at`, the device's clock, `runner.orchestrator`, `runner.orchestrator_state`.
- hub knows today: its own bound `TAKEOVER_BOUND_SECONDS` (`agent_hub.agents.orchestrator`: `_parked_of`, `expire_restores`, the job `agents.restore_bound`), which the device's constant copies; it orders the takeover (`adopt`) within that bound.
- two devices differ: Only when the constants of the hub and the device differ between releases: the device forgets a state the hub still offers for a takeover, or keeps one the hub has revoked.
- verdict: moves
- why: a policy threshold and a schedule, not a physical necessity (ADR-820 section 3, `REVIEW.md` "A device decides nothing (E-76)"): the sweep's schedule and the takeover bound belong to the hub, which orders the takeover and the forgetting; `_adoptable`'s copy of the bound is removed once the hub's order is authoritative.
  Added after #1993 (3f5d9044d), which brought the name; the inventory had missed it.
- adr538: P4 (the state leaves the runner)
- risk: medium

### MI-25  The step machine and schedule of the working-mode drivers
- where: `src/agent_runner/modes/drivers.py` `run_once` (328), `_one` (346), `_current` (163), `_main_session` (154), `request` (182), `_report` (306), `_stop_others` (321), `TestDriver.step` (117), `DRIVERS` (124); `src/agent_runner/modes/reconcile.py` `drivers_step` (21)
- names: `agent_runner.modes.drivers:run_once`, `agent_runner.modes.drivers:_one`, `agent_runner.modes.drivers:_current`, `agent_runner.modes.drivers:_main_session`, `agent_runner.modes.drivers:request`, `agent_runner.modes.drivers:_report`, `agent_runner.modes.drivers:DRIVERS`, `agent_runner.modes.drivers:TestDriver`, `agent_runner.modes.drivers:START`, `agent_runner.modes.reconcile:drivers_step`
- kind: schedule, choose, local-state, fallback, policy-check
- decides: Which step a mode's driver takes next and when (`next_at`), which operations it requests in the name of the person who chose the mode, which session of the task is "the main session" (the last live one), that a mode is held while its chooser no longer writes in the workgroup, and that an unreachable hub counts as "mode still on".
- inputs: The stored section `task_modes`, `runner.mode_driver`, the hub's last reported driver state (takeover), the device's clock, the verified log (`acting.still_acting`).
- hub knows today: The inputs and the outcome: it sends the modes and stores the driver state the device reports (`driver_state`, `src/agent_hub/db/migrations/0057_task_modes.sql`); it decides `chooser_left` itself (`src/agent_hub/modes/signals.py`).
  It does not run the steps.
- two devices differ: Two devices that both hold a live main session of the task (during a move) both step the driver and request operations twice; schedules follow each device's clock; a driver's logic changes device by device with a release.
- verdict: moves
- why: A driver is deterministic platform logic over state the hub already holds; the hub should run the step machine and send the device only "request this operation for this session" and "wake this session".
  The catalogue has only the test driver today; the risk becomes high once a driver with real effects exists.
- adr538: none
- risk: medium

### MI-26  Rate budget of the drivers per GitHub identity
- where: `src/agent_runner/modes/drivers.py` `Budget.take` (134), `_one` (354-358)
- names: `agent_runner.modes.drivers:Budget`, `agent_runner.modes.drivers:BUDGET_PER_HOUR`, `agent_runner.modes.drivers:WINDOW`
- kind: threshold, local-state, schedule
- decides: That all drivers of this device together take at most 600 GitHub reads per identity and hour, and that a step without a unit waits for the next window.
- inputs: `runner.mode_rate` of this device, the device's clock.
- hub knows today: nothing.
- two devices differ: The budget is per device, not per identity: with two devices the same identity gets 1200 per hour, with ten 6000, above GitHub's 5000.
- verdict: moves
- why: A quota of one account across the platform can only be kept by one party; from P4 the central executor makes every GitHub call and should hold the budget.
- adr538: P4 (the GitHub reads move; the budget is not named and needs to move with them)
- risk: medium

### MI-27  Order and resume rule of a driver's wake
- where: `src/agent_runner/modes/drivers.py` `wake` (205), `_instruction_waits` (245), `_instruction_first` (259), `_wake_vm` (271), `_wake_due` (286)
- names: `agent_runner.modes.drivers:wake`, `agent_runner.modes.drivers:_instruction_waits`, `agent_runner.modes.drivers:_instruction_first`, `agent_runner.modes.drivers:_wake_vm`, `agent_runner.modes.drivers:_wake_due`, `agent_runner.modes.drivers:WAKE`, `agent_runner.modes.drivers:WAKE_LINE`
- kind: schedule, local-state, policy-check
- decides: That a person's waiting instruction goes first and the wake waits, that a suspended session is resumed for the wake, that the wake is held (stored for nobody) while the chooser no longer writes in the workgroup, and the wake's text.
- inputs: The delivery queue of this device, `runner.mode_driver.wake_ref`, the session state, the verified log.
- hub knows today: The outcome as a platform turn; not a deferred or held wake (`wake_deferred` is a log line).
- two devices differ: A wake left in `wake_ref` is lost when the task moves to another device before it went out.
- verdict: moves
- why: The hub should issue the wake as a platform prompt in the same ordered queue as the persons' prompts, so order, hold and resume follow the one prompt path; the device delivers.
- adr538: none
- risk: medium

### MI-28  The quote check of `task.mode`
- where: `src/agent_runner/modes/quote.py` `instructed` (31), `fold` (26); `src/agent_runner/modes/op_prechecks.py` `mode_check` (23)
- names: `agent_runner.modes.quote:instructed`, `agent_runner.modes.quote:fold`, `agent_runner.modes.quote:MIN_QUOTE`, `agent_runner.modes.op_prechecks:mode_check`
- kind: policy-check, admit
- decides: Whether a session may switch a mode on: only when the quote (at least 3 characters, white space and case folded) is part of the newest accepted prompt of the acting person in this main session.
- inputs: The decrypted prompt in the device's store, the operation's acting user, the session's depth.
- hub knows today: The outcome (the operation is registered `rejected`); the hub cannot read the prompt.
  It decides the rest bindingly (mode offered, chooser has `wg:write`, needs).
- two devices differ: A prompt already pruned on one device (MI-19, one day) proves nothing there, so the same request is refused on one device and accepted on another.
- verdict: moves
- why: ADR-538 section 7 already places it: "the quote check of `task.mode` at the party that verifies the prompt".
- adr538: P7
- risk: medium

### MI-29  What a missing `task_modes` section means
- where: `src/agent_runner/modes/state.py` `store` (67); `src/agent_runner/modes/reconcile.py` `modes_step` (14)
- names: `agent_runner.modes.state:store`, `agent_runner.modes.reconcile:modes_step`
- kind: fallback, local-state
- decides: That a desired state without the section switches every mode off on the device, and that without any desired state the stored modes stay and the drivers keep running on them.
- inputs: The last desired state, `runner.task_mode`.
- hub knows today: The hub decides the modes; it does not know that a device runs on a stale copy.
- two devices differ: A device that lost the hub keeps driving a mode a person already switched off.
- verdict: moves
- why: Follows MI-25: once the hub runs the drivers the device needs no stored copy for them; for the harness line the section should be mandatory, and a state without it should be an error.
- adr538: none
- risk: low

### MI-30  Personal rules: opened on the device, dropped after half a second
- where: `src/agent_runner/rules/session_request.py` `personal_rules` (71), `amend` (100), `quoted` (93), `usable` (53)
- names: `agent_runner.rules.session_request:personal_rules`, `agent_runner.rules.session_request:amend`, `agent_runner.rules.session_request:quoted`, `agent_runner.rules.session_request:usable`, `agent_runner.rules.session_request:FETCH_TIMEOUT_S`, `agent_runner.rules.session_request:RULES_MAX_CHARS`, `agent_runner.rules.session_request:CONTEXT_MAX_CHARS`
- kind: fallback, threshold, policy-check, local-state
- decides: Whether a session starts with its owner's personal rules: not when the record is not cached and the hub does not answer within 0.5 s, not when the key is missing here, not when the text would pass the older guest's context bound.
- inputs: The device's credential cache, the owner's `CK` held here, the guest version of the VM, the device's clock.
- hub knows today: nothing; the reason is a log line (`runner.rules unusable`, `too_long`).
- two devices differ: The same person's session follows their standing rules on one device and silently not on another (cold cache, missing key).
- verdict: moves
- why: ADR-538 section 2 moves it: the central executor opens the record and hands the rules sealed to the guest; a start without usable rules should be a decision the hub sees, not a silent default.
- adr538: P4
- risk: high

### MI-31  The effective rights profile computed on the device, and "no section means every right"
- where: `src/agent_runner/profiles/state.py` `effective` (80), `store` (51), `remember_child` (66), `named` (102); `src/agent_runner/profiles/reconcile.py` `step` (13)
- names: `agent_runner.profiles.state:effective`, `agent_runner.profiles.state:store`, `agent_runner.profiles.state:remember_child`, `agent_runner.profiles.state:named`, `agent_runner.profiles.reconcile:step`
- kind: fallback, local-state, choose
- decides: Which profile a session works under: the hub's entry, else the answer remembered for a child, else the parent's (walked up the local session rows), else none; and that a desired state without the section deletes the stored profiles, which means every right for every session.
- inputs: The last stored section `agent_profiles`, `runner.session_profile`, `runner.session`.
- hub knows today: The hub decides the same thing too (the module says it "computes the effective profile of every session"); it does not know which copy or fallback the device applies.
- two devices differ: A device with a stale or cleared section lets a restricted session (review, read-only, orchestrator) request operations another device refuses: a rights difference.
- verdict: moves
- why: The hub should send the effective profile with every session start order and every operation's registration answer, so the device needs no inheritance walk and no stored section; a missing profile statement should fail closed.
- adr538: none
- risk: high

### MI-32  Enforcement of the profile on operations, tools and reads
- where: `src/agent_runner/profiles/check.py` `operation` (43), `tool` (61), `read_refusal` (84), `read_profile` (77); `src/agent_runner/profiles/model.py` `allows` (55), `within` (59), `ceiling_at_hub`, `tool_type` (65)
- names: `agent_runner.profiles.check:operation`, `agent_runner.profiles.check:tool`, `agent_runner.profiles.check:read_refusal`, `agent_runner.profiles.check:read_profile`, `agent_runner.profiles.check:WORKGROUP_WIDE`, `agent_runner.profiles.model:allows`, `agent_runner.profiles.model:within`, `agent_runner.profiles.model:ceiling_at_hub`,
  `agent_runner.profiles.model:tool_type`, `agent_runner.profiles.model:TOOL_PREFIXES`, `agent_runner.profiles.model:TOOL_NAMES`, `agent_runner.profiles.model:BROWSER_INPUT`, `agent_runner.profiles.model:RIGHTS`
- kind: policy-check, admit
- decides: Whether an operation type, a child's profile, a work VM or browser tool call, or a read beyond the session's reach is refused, including the mapping of tools to operation types and rights (the contract's `tools` map; since ADR-912 the browser tools that act in a page stand for the right `browser.input`, which the hub puts into the profile) and the list of workgroup-wide reads.
  The `within` check of a child profile is skipped for a session whose profile the hub marked `children_at_hub` (the orchestrator session of ADR-1012; second review of #1012, rule E-76): the runner reads the field the hub sends to a runner that announced `profile.tools` and no longer recognises `task_orchestrator` by name; from an older hub the field is missing and the `within` check applies.
- inputs: The effective profile (MI-31), the operation or tool name, its arguments.
- hub knows today: For operations the hub checks too (`profiles/session_request.py` says "the runner and the hub still check every request"); for tool calls and reads answered on the device the hub sees only the audit.
- two devices differ: The tool mapping and the read list change with the device's release, so the same session is refused a tool or a read on one device and not on another.
- verdict: moves
- why: For operations the hub's registration is the binding check and the local one can go; the tool-to-type mapping and the read reach should come from the hub with the profile, and the read tools move to the central executor anyway.
- adr538: P7 (platform read tools answered by the central executor; checks of content in the guest)
- risk: high

### MI-33  Merge criteria and separation of duties judged from this device's operation rows
- where: `src/agent_runner/reviews/criteria.py` `refusal` (59), `counted` (43), `active` (38), `approvals_of` (87); `src/agent_runner/reviews/store.py` `verdicts` (69), `committers` (64), `session_commits` (59); `src/agent_runner/reviews/op_prechecks.py` `verdict_check` (21), `report_check` (30); `src/agent_runner/reviews/executors.py` `verdict` (21); called from `github/merge.py` (183-250, 395)
- names: `agent_runner.reviews.criteria:refusal`, `agent_runner.reviews.criteria:counted`, `agent_runner.reviews.criteria:active`, `agent_runner.reviews.criteria:approvals_of`, `agent_runner.reviews.store:verdicts`, `agent_runner.reviews.store:committers`, `agent_runner.reviews.store:session_commits`, `agent_runner.reviews.op_prechecks:verdict_check`,
  `agent_runner.reviews.op_prechecks:report_check`, `agent_runner.reviews.executors:verdict`
- kind: policy-check, admit, local-state
- decides: Whether a pull request may be merged (enough passed verdicts of the right profile on the head, none rejected, checks green, approvals), whether a session may give a verdict on a head it wrote, and whether a `security.report` names a known test run, all from `runner.operation` of this device ("found on this device").
- inputs: The workgroup's merge criteria and `separate_duties` (a setting the device reads from its events), the device's own operation rows with their parameters and results, the profile name the device stamped into each verdict.
- hub knows today: The operation rows without parameters and results (the module says "the hub cannot read" them); not the outcome of the criteria.
  `github.list_reviews` reads the same local rows.
  Since the ADR-1417 addendum of 2026-12-21 it also lists the verdicts of the session's own task from every device, from the hub's registration of the task's operations and their signed results (`results.task_verdicts`); the merge criteria still read only the local rows.
- two devices differ: A verdict given by a review session on another device does not count; a session that committed on another device is not seen as a committer, so separation of duties can be bypassed by where sessions run; a merge is refused on one device and allowed on another.
- verdict: moves
- why: One party must see all verdicts and commits of a pull request.
  `github.merge` moves to the central executor (P4); the criteria and the verdict records must be judged there (or at the hub from metadata: head, outcome, profile, session), not from one device's rows.
- adr538: P4 for `github.merge` itself and P7 for the text of `review.verdict` and `security.report`; the criteria check is not named in either and needs its own step
- risk: high

### MI-34  Contract form chosen by the guest version of the VM
- where: `src/agent_runner/profiles/session_request.py` `amend` (43), `knows_profiles` (29); `src/agent_runner/rules/session_request.py` `amend` (100-112)
- names: `agent_runner.profiles.session_request:PROFILE_GUEST`, `agent_runner.profiles.session_request:knows_profiles`, `agent_runner.profiles.session_request:amend`, `agent_runner.rules.session_request:RULES_GUEST`
- kind: fallback, choose
- decides: Whether the guest gets the field `profile` (guest 0.4.0 and later) and `harness.personal_rules` (0.17.0 and later), or the older form (a harness line only; the rules quoted in the context).
- inputs: The guest version of the golden the session's VM was cloned from.
- hub knows today: The golden and guest versions as reported; it does not choose the form.
- two devices differ: A session on an older guest gets no `profile` field, so only the checks of MI-32 restrict it there.
- verdict: stays
- why: Only the device knows which guest its own VM runs at the moment of the call and must speak that guest's closed contract.
  The gates end when the minimum guest stand is raised.
- adr538: P3 raises the minimum guest stand; P4 moves the rules
- risk: low

### MI-35  When an own device updates itself, and when it rolls back
- where: `src/agent_runner/install/update.py` `check` (237), `_feed` (217), `due` (75), `resume` (185), `wait_healthy` (174), `healthy` (160), `rollback` (132); `src/agent_runner/install/runnerctl.py` `status` (103); `src/agent_runner/install/state.py` `Maintenance` (45)
- names: `agent_runner.install.update:check`, `agent_runner.install.update:_feed`, `agent_runner.install.update:due`, `agent_runner.install.update:resume`, `agent_runner.install.update:wait_healthy`, `agent_runner.install.update:CHECK_EVERY`, `agent_runner.install.update:GRACE`, `agent_runner.install.update:WINDOW`, `agent_runner.install.update:HEALTH_TIMEOUT_S`,
  `agent_runner.install.update:MAX_ATTEMPTS`, `agent_runner.install.runnerctl:BUSY_STATES`, `agent_runner.install.state:Maintenance`
- kind: schedule, admit, threshold, retry-policy, local-state, measure-decide, fallback
- decides: Which runner version the device runs and from when: it reads the feed hourly, installs between 02:00 and 05:00 local time or after 7 days, only while no session is busy, rolls back when no new hub connection appears within 10 minutes, and never tries a version again that failed twice.
- inputs: The signed `latest.json` in the hub's download area, the device's local hour and clock, its own session states, `maintenance.json` (first seen, attempts, bad versions).
- hub knows today: It serves the feed files an operator placed (`src/agent_hub/downloads/routes.py`); it does not order an update and does not know the device's `bad` list or pending update (whether it knows the running version was not verified).
- two devices differ: Devices run different releases for up to a week and each in its own time zone; a device that marked a version bad stays behind for good without the hub knowing why.
  Every other decision of this inventory then differs by version.
- verdict: moves
- why: The hub should order version and time per device (it knows the sessions and can drain the device first) and learn the result.
  Verifying the release signature, swapping the payload and the way back when the new daemon does not come up stay on the device.
  Own devices of an organization only.
- adr538: none
- risk: medium

### MI-36  When the device builds a golden or work image, and repair of its own daemons
- where: `src/agent_runner/install/root.py` `maintain` (539), `ensure_golden` (445), `ensure_work_image` (462), `ensure_watcher` (498), `_started_status` (215), `postinstall` (230), `prune_versions` (129); `src/agent_runner/install/daemons.py` `maintenance_plist` (54)
- names: `agent_runner.install.root:maintain`, `agent_runner.install.root:ensure_golden`, `agent_runner.install.root:ensure_work_image`, `agent_runner.install.root:ensure_watcher`, `agent_runner.install.root:prune_versions`, `agent_runner.install.daemons:MAINTENANCE_INTERVAL_S`
- kind: schedule, choose, measure-decide
- decides: Every 15 minutes: build a golden when no ready one has the installed pins (an own device only once a session needed one), build a work image when the newest is not from the installed sources, load the network-boundary watcher again when it does not run, and remove the whole installation when the runner's status says the hub removed the device.
- inputs: The installed payload's pins, `image list` and `workvm image list` of the runner, launchd's state, the runner's status (`removed`, `revoked`, `enrolled`, `kind`), the on-demand marker below the runner's home.
- hub knows today: The outcome (golden and guest versions reported; the removal is the hub's own order).
  It does not order a build.
- two devices differ: Devices switch to a new guest at different times; an own device builds none until its first session.
- verdict: moves
- why: The hub should say which image version a device must have and when to build (with MI-14 and MI-35).
  The other parts of the maintenance run stay on the device: restarting its own firewall watcher is a safety interlock, removing the installation carries out the hub's removal, and pruning old payload versions is its own disk.
- adr538: none
- risk: medium

### MI-37  Minimum hardware of a Mac that may become a device
- where: `src/agent_runner/install/preflight.py` `run_checks` (48)
- names: `agent_runner.install.preflight:run_checks`, `agent_runner.install.preflight:MIN_MACOS`, `agent_runner.install.preflight:MIN_MEMORY_GIB`, `agent_runner.install.preflight:MIN_FREE_GIB`
- kind: admit, threshold
- decides: Whether a Mac qualifies: macOS 14 or later, Apple silicon, virtualization, at least 16 GiB memory and 50 GiB free.
- inputs: `sw_vers`, `sysctl`, the free disk space.
- hub knows today: nothing of the check; it sees the enrollment afterwards.
- two devices differ: Only by the release of the installer used.
- verdict: moves
- why: The measurements are the device's; the thresholds are an admission rule the hub should apply at enrollment from the reported facts.
  The hard facts (no virtualization, wrong architecture) stay as a local refusal.
- adr538: none
- risk: low

### MI-38  Account the runner runs as, and the settings an own device gets
- where: `src/agent_runner/install/owner.py` `resolve` (100), `lookup` (48); `src/agent_runner/install/runnerctl.py` `runner_env` (28); `src/agent_runner/install/root.py` `enroll_pending` (191), `context` (224)
- names: `agent_runner.install.owner:resolve`, `agent_runner.install.owner:MIN_UID`, `agent_runner.install.runnerctl:runner_env`, `agent_runner.install.root:enroll_pending`
- kind: choose, fallback
- decides: Which local account owns the runner (the recorded one, else the one of the request file, else the user at the screen), and the fixed settings of an own device: hub and root key from the signed manifest, `LOGIN_AUTOMATION=off`, `VM_PREFIX=dfx-`, `TEST_MODE=1` for an `http://` hub.
- inputs: `maintenance.json`, the spool, the console user, the signed manifest.
- hub knows today: The device after enrollment; nothing of the account.
- two devices differ: Only local.
- verdict: stays
- why: Only the Mac knows its accounts; the hub address and root key come from the release signature the device verifies, which is the trust bootstrap before any hub contact.
- adr538: none (`LOGIN_AUTOMATION` goes with P6)
- risk: low

### MI-39  Login program downloaded onto the host
- where: `src/agent_runner/install/hosttools.py` `ensure` (45); called from `install/root.py` `postinstall` (249), `maintain` (561)
- names: `agent_runner.install.hosttools:ensure`, `agent_runner.install.hosttools:NAME`
- kind: choose, schedule
- decides: That the host gets the login program binary pinned in the signed manifest, fetched at installation and checked every maintenance run.
- inputs: The manifest's `fetch` entry named by `hosttools.NAME`.
- hub knows today: nothing.
- two devices differ: Different pinned login programs per release.
- verdict: removed
- why: ADR-538 section 6 removes the download of the login program for the host (`install/hosttools.py`); a runner device needs no login program.
- adr538: P6 for platform devices; open decision D-538-1 for devices of an organization
- risk: medium

### MI-40  The doctor's verdicts stay on the device
- where: `src/agent_runner/doctor/checks.py` all `check_*` functions (286-761); `src/agent_runner/doctor/storage.py`; `src/agent_runner/doctor/cli.py` `cmd_doctor` (379), `cmd_status` (174), `workvm_slots` (345)
- names: `agent_runner.doctor.checks:MIN_LANDLOCK_ABI`, `agent_runner.doctor.checks:CREDENTIAL_SETTINGS`, `agent_runner.doctor.checks:CREDENTIAL_TABLES`, `agent_runner.doctor.checks:LOGIN_PROGRAMS`, `agent_runner.doctor.checks:check_hardware_only`, `agent_runner.doctor.cli:cmd_doctor`, `agent_runner.doctor.cli:cmd_status`
- kind: measure-decide, threshold
- decides: nothing the daemon acts on: it measures the host, store, images, open files and what of a credential function is left (`hardware_only`), and prints the result to the person at the terminal.
- inputs: The device's own state, one signed `GET /v1/device/state`.
- hub knows today: nothing of the results.
- two devices differ: A device that fails a check (clock skew, boundary watcher down, `hardware_only`) keeps receiving work, because nobody but the person at the terminal sees it.
- verdict: stays
- why: measuring and reporting the device's own state is the device's part; `MIN_LANDLOCK_ABI` and the credential lists are requirements of the release itself.
  The verdict thresholds for clock skew, queue age and guest stand were split off as RV-05 by Review 2.
  `check_login_cli`, `check_operator_subscriptions` and `check_operator_github` go with P6.
- adr538: P0 added `hardware_only`; P6 removes `login_cli` and lets `hardware_only` fail
- risk: medium

### MI-41  Stop markers that only a person at the device can clear
- where: `src/agent_runner/doctor/cli.py` `_clear` (322); `src/agent_runner/doctor/checks.py` `clearable` (764), `clear_marker` (769), `check_sync` (749)
- names: `agent_runner.doctor.cli:_clear`, `agent_runner.doctor.checks:clearable`, `agent_runner.doctor.checks:clear_marker`, `agent_runner.doctor.checks:OPERATOR_KEYS`, `agent_runner.doctor.checks:ORG_STOPPED`
- kind: local-state
- decides: That the device stays stopped for an organization, for the platform log or for sync (`org_stopped_<id>`, `platform_stopped`, `sync_fatal` in `runner.sync_state`) until someone runs `agent-runner doctor --clear` on it and restarts the daemon.
- inputs: The markers the daemon wrote when a log did not verify or the outbox numbering conflicted.
- hub knows today: The alert that set a marker (for example the audit `log_fork`, MI-16); not whether the marker is still set or was cleared.
- two devices differ: One device serves an organization, another silently does not, and the hub keeps placing work there.
- verdict: stays
- why: The stop protects the device from a hub whose log forked (zero trust), so the hub must not be able to lift it.
  The state of the markers should be reported so the hub stops placing work on a stopped device.
- adr538: none
- risk: medium

### MI-42  The daemon restarts itself
- where: `src/agent_runner/selfcheck/check.py` `SelfCheck.look` (250), `SelfCheck.ask` (279), `SelfCheck._decide` (295), `SelfCheck._threads` (244), `probe` (175); `src/agent_runner/selfcheck/tasks.py` `watch` (119), `ask` (106), `_restart` (65); `src/agent_runner/metrics/tasks.py` `one_round` (132), `run` (162), `_paused` (186)
- names: `agent_runner.selfcheck.check:SelfCheck.look`, `agent_runner.selfcheck.check:SelfCheck._decide`, `agent_runner.selfcheck.check:PROBE_S`, `agent_runner.selfcheck.check:RESTART_AFTER_S`, `agent_runner.selfcheck.check:RESTART_MEMORY_BYTES`, `agent_runner.selfcheck.check:RESTARTS_PER_HOUR`, `agent_runner.selfcheck.check:RESTART_REASONS`, `agent_runner.selfcheck.check:OWN_SHARE`,
  `agent_runner.selfcheck.check:CLEAR_ROUNDS`, `agent_runner.selfcheck.tasks:SAVE_TIMEOUT_S`, `agent_runner.metrics.tasks:ROUND_LIMIT_S`, `agent_runner.metrics.tasks:CANCEL_GRACE_S`, `agent_runner.metrics.tasks:STALL_THRESHOLD`
- kind: measure-decide, threshold, local-state, retry-policy
- decides: That the daemon ends itself for a restart when it cannot start a thread or open a file, or holds more than 4 GiB, for a minute, or when its sampling round hangs (not ended 10 s after its cancel at 60 s, or cut three times in a row; 2026-12-11); at most three times an hour.
- inputs: Probes of the process itself every 15 s, its memory, the sampling round's own progress, the restart times in `runner.sync_state`.
- hub knows today: nothing directly (a log alarm and a local metric); it sees the reconnect.
- two devices differ: Nothing beyond the device; the restart interrupts what the daemon was carrying for a moment.
- verdict: stays
- why: A process that cannot start a thread or a subprocess cannot reliably ask the hub either; only it can notice and heal its own limits.
  This is a last-line interlock that should also report each restart and its reason to the hub after the new start.
- adr538: none
- risk: low

## Notes

- **Read scope.**
  Every `.py` file of the group was read completely.
  Use sites of the config settings outside the group (`vm/`, `workvm/`, `contexts/`, `mac/`, `admission.py`, `sessions/service.py`, `github/merge.py`) were only located by search, not read; the items name them so the groups that own those files can attach the decision logic. "hub knows today" was checked in `src/agent_hub` only for MI-17, MI-25 and MI-35;
  elsewhere it rests on the runner's docstrings and is marked where unverified.
- **Config is the root of most differences.**
  MI-01 to MI-09 and MI-12 need one common mechanism: a device settings section the hub sends (in `GET /v1/device/state` or per order) and the device applies, with `runner.env` reduced to MI-13.
  Implement that mechanism once; then each group of settings moves by deleting its `AGENT_RUNNER_*` name (refused with `config_invalid`, as ADR-538 section 6 does for the credential settings).
  Defaults in the code (`_INTEGERS`) are themselves decisions: after the move a missing value should be an error, not a default.
- **`MAC_OPERATORS` (MI-12) and `MODEL_CATALOG` (MI-09) are missing from ADR-538 section 6.**
  Both are access or product policy in a device file and are neither refused by the strip nor reported by `hardware_only`.
- **`GUEST_OPERATOR_ROOT` (MI-10)** is explicitly kept on the device by ADR-538 section 1.
  Moving its value to the hub contradicts no rule there (it concerns the VMs only) but needs a note in that ADR.
- **Rights: MI-31, MI-32 and MI-33 belong together.**
  The profile name the device stamps into a verdict (`reviews/executors.py`) comes from MI-31, and the merge criteria compare it.
  MI-33 is the item with the largest functional gap today: verdicts and committers are counted per device, which is wrong as soon as review and development sessions run on different devices.
  Nothing in ADR-538 names the criteria check; it should move with `github.merge` (P4).
- **Fail-open defaults.**
  MI-31 (no section means every right), MI-29 (stale modes keep running) and MI-30 (no rules after 0.5 s) are the places where a missing answer of the hub silently widens or changes behaviour.
  Each should become fail-closed or an explicit statement of the hub.
- **Hub code that already decides the same thing:** the hub's effective profile computation (MI-31, MI-32); the hub's signals `operation.finished` and `subagent.finished` (MI-17, the hub only has to write the ping row); `src/agent_hub/modes` holds the driver state and decides `chooser_left` (MI-25).
- **Driver items MI-25, MI-26, MI-27, MI-29 should be implemented together**, and before a second driver is added to `DRIVERS`: today only the test driver exists, so the move is cheap.
- **Orchestrator items:** MI-22 is planned by ADR-538 P4.
  MI-24 (never suspend, never checkpoint) depends on `orchestrator.store.session_ids`, which the idle-suspend and checkpoint code of other groups reads; whoever moves the idle timeouts (MI-03) must carry this exemption as a per-session property from the hub.
  MI-20 stays, but only its log-verified part; its outcome needs a report path.
- **Items marked "stays" that still need a report to the hub:** MI-16 (held and skipped events), MI-20 (skip reason), MI-40 (doctor results), MI-41 (stop markers), MI-42 (self restarts).
  Without it the hub places work on a device that will not do it.
  One small "device condition" report covers all five.
- **Update and images (MI-14, MI-35, MI-36) are one package:** the hub names the runner version and the image version per device and the time; the device verifies signatures, builds, swaps and rolls back.
  Until then version skew multiplies every other difference in this inventory.
- **Items with a mixed outcome under a one-word verdict:** MI-10 (`GUEST_OPERATOR_ROOT` moves; `LOGIN_AUTOMATION` and `LOGIN_SANDBOX` are removed with P6) and MI-36 (the image builds move; watcher repair, the ordered removal and version pruning stay).
- **Unsure:** MI-19 (retention periods are in modules of other groups; pruning the device's own store stays, but periods that bound a function are policy) and MI-23 (16 parallel relays: memory bound or rate limit).

Since WP-00 (2026-12-21, #1966) the settings of `config.MOVED_TO_HUB` named in this group are the hub's `decisions` (`hub.device_decision`, ADR-820); the device reads none of them.
