# Runner logic inventory: guest agent and legacy modules

## Modules

- `src/agent_guest/__init__.py` | none - version constant only
- `src/agent_guest/__main__.py` | none - command line entry
- `src/agent_guest/apisock.py` | none - local socket transport
- `src/agent_guest/attach.py` | none - ssh/tmux mechanics
- `src/agent_guest/authguard.py` | GU-08
- `src/agent_guest/capacity.py` | GU-14
- `src/agent_guest/catalog.py` | GU-09, GU-10
- `src/agent_guest/clock.py` | none - time and IDs
- `src/agent_guest/config.py` | GU-16, GU-26, GU-29
- `src/agent_guest/contexts.py` | GU-21, GU-27, GU-35
- `src/agent_guest/contract_version.py` | none - version from files
- `src/agent_guest/control.py` | GU-08, GU-21
- `src/agent_guest/delivery.py` | GU-16, GU-17, GU-34
- `src/agent_guest/draftpr.py` | GU-22
- `src/agent_guest/driver.py` | GU-01, GU-02
- `src/agent_guest/fault.py` | GU-29
- `src/agent_guest/files.py` | GU-04, GU-26
- `src/agent_guest/gateway.py` | GU-09, GU-10, GU-11, GU-12, GU-13, GU-14
- `src/agent_guest/gateway_credentials.py` | GU-10, GU-12
- `src/agent_guest/harness.py` | GU-01, GU-03, GU-24
- `src/agent_guest/hook_summary.py` | GU-26
- `src/agent_guest/hooks.py` | GU-14, GU-19
- `src/agent_guest/hublink.py` | none - signs in with the hub's single-use code and reports the VM's health at the period the hub names; the hub decides the link's state and its bounds (transport, crypto)
- `src/agent_guest/journal.py` | GU-21
- `src/agent_guest/limits.py` | GU-26
- `src/agent_guest/mcp.py` | AG-01, AG-02, GU-07
- `src/agent_guest/memory.py` | none - own process memory
- `src/agent_guest/metrics.py` | none - measures and reports
- `src/agent_guest/orchestrator.py` | DV-06, GU-28, RV-07
- `src/agent_guest/peer.py` | none - socket owner lookup
- `src/agent_guest/pings.py` | none - stores hub pings
- `src/agent_guest/policy.py` | GU-01, GU-02, GU-04, GU-05
- `src/agent_guest/profiler.py` | RV-11
- `src/agent_guest/profiles.py` | GU-03, GU-06
- `src/agent_guest/prompts.py` | GU-18
- `src/agent_guest/registry.py` | none - module discovery only
- `src/agent_guest/routing.py` | GU-14
- `src/agent_guest/scanner.py` | GU-26
- `src/agent_guest/schema.py` | none - schema validator only
- `src/agent_guest/screenshots.py` | none - records the path a screenshot tool's answer names as written (observation); which tools' files an export into the hub's storage leaves out is the hub's `contexts.exclude` (ADR-072 addendum 2026-12-12)
- `src/agent_guest/server.py` | GU-14
- `src/agent_guest/sessions.py` | GU-15, GU-20, GU-22, GU-24, GU-25, GU-30, RV-08
- `src/agent_guest/state.py` | none - carries out assignment
- `src/agent_guest/ticker.py` | none - thread scheduling mechanic
- `src/agent_guest/tmux.py` | none - tmux mechanics
- `src/agent_guest/toolsready.py` | none - records a fact
- `src/agent_guest/transcript.py` | AG-04, GU-26
- `src/agent_guest/waiting.py` | GU-23
- `src/agent_guest/rules_notice.py` | none - hands the rules of the start to a conversation that began under others, in parts
- `src/agent_guest/sandbox/__init__.py` | none - empty file
- `src/agent_guest/sandbox/landlock.py` | none - own kernel enforcement
- `src/agent_guest/sandbox/probe.py` | none - self-test probe
- `src/agent_guest/sandbox/selftest.py` | none - self-test, reports
- `src/agent_guest/sandbox/settings.py` | GU-01, GU-04, GU-19
- `src/agent_guest/sandbox/unit.py` | GU-25
- `src/agent_guest/control_routes/__init__.py` | none - empty file
- `src/agent_guest/control_routes/assign.py` | none - carries out assignment
- `src/agent_guest/control_routes/capture.py` | GU-26
- `src/agent_guest/control_routes/context.py` | GU-20, GU-27
- `src/agent_guest/control_routes/control.py` | GU-27
- `src/agent_guest/control_routes/credential.py` | none - hand-off slot only
- `src/agent_guest/control_routes/draft_pr.py` | GU-22
- `src/agent_guest/control_routes/files.py` | none - carries out import/export
- `src/agent_guest/control_routes/health.py` | none - reports state
- `src/agent_guest/control_routes/hook_summary.py` | GU-26
- `src/agent_guest/control_routes/hooks.py` | GU-02, GU-03, GU-05
- `src/agent_guest/control_routes/hub_link.py` | none - takes the runner's single-use code of the VM's link to the hub and hands it to the guest's own link; nothing is chosen
- `src/agent_guest/control_routes/journal.py` | none - journal transport
- `src/agent_guest/control_routes/journal_checkpoint.py` | AG-03
- `src/agent_guest/control_routes/metrics.py` | none - reports metrics
- `src/agent_guest/control_routes/notice.py` | none - hands out notice
- `src/agent_guest/control_routes/orchestrator.py` | GU-28
- `src/agent_guest/control_routes/pending.py` | AG-01, GU-06
- `src/agent_guest/control_routes/pings.py` | none - stores hub pings
- `src/agent_guest/control_routes/profile.py` | none - carries out request
- `src/agent_guest/control_routes/prompts.py` | GU-18
- `src/agent_guest/control_routes/sessions.py` | none - routes to manager
- `src/agent_guest/control_routes/tools.py` | none - records a fact
- `src/agent_guest/control_routes/turns.py` | GU-09, GU-19
- `src/agent_guest/control_routes/waiting.py` | GU-23
- `src/agent_guest/api_routes/__init__.py` | none - empty file
- `src/agent_guest/api_routes/health.py` | none - reachability probe
- `src/agent_guest/api_routes/hooks.py` | none - route table only
- `src/agent_guest/api_routes/mcp.py` | GU-07
- `src/agent_guest/api_routes/model.py` | GU-12
- `src/agent_guest/api_routes/orchestrator_mcp.py` | none - forwards to tool
- `src/agent_guest/hook_addons/__init__.py` | none - empty file
- `src/agent_guest/hook_addons/compaction.py` | GU-09
- `src/agent_guest/hook_addons/draft_pr.py` | GU-22
- `src/agent_guest/hook_addons/file_changes.py` | none - reports written file
- `src/agent_guest/hook_addons/idle.py` | none - reports turn end
- `src/agent_guest/hook_addons/instruction_waiting.py` | GU-23
- `src/agent_guest/hook_addons/notice.py` | none - hands out notice
- `src/agent_guest/hook_addons/pings.py` | none - hands out notice
- `src/agent_guest/mcp_tools/__init__.py` | none - empty file
- `src/agent_guest/mcp_tools/_forward/__init__.py` | AG-01
- `src/agent_guest/mcp_tools/request_operation.py` | AG-01, GU-06, GU-22
- `src/agent_guest/mcp_tools/dfx_debug.py` | GU-06
- `src/agent_guest/mcp_tools/get_notifications.py` | none - reads stored pings
- `src/agent_guest/mcp_tools/get_operation.py` | none - forwards a read
- `src/agent_guest/mcp_tools/get_subagent_result.py` | none - forwards a read
- `src/agent_guest/mcp_tools/get_task.py` | none - forwards a read
- `src/agent_guest/mcp_tools/get_whiteboard.py` | none - forwards a read
- `src/agent_guest/mcp_tools/list_members.py` | none - forwards a read
- `src/agent_guest/mcp_tools/get_context.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/get_metrics.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/get_task_messages.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/get_usage.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/list_audit.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/list_operations.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/list_tasks.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/list_workgroup_operations.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/list_workgroups.py` | none - one-line read forwarder
- `src/agent_guest/mcp_tools/workvm_browse.py` | none - one-line work-VM forwarder
- `src/agent_guest/mcp_tools/workvm_exec.py` | none - one-line work-VM forwarder
- `src/agent_guest/mcp_tools/workvm_kill.py` | none - one-line work-VM forwarder
- `src/agent_guest/mcp_tools/workvm_output.py` | none - one-line work-VM forwarder
- `src/agent_guest/mcp_tools/workvm_status.py` | none - one-line work-VM forwarder
- `src/agent_guest/mcp_tools/workvm_sync.py` | none - one-line work-VM forwarder
- `src/agent_guest/mcp_tools/browser_click.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_dialog.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_download.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_evaluate.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_hover.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_navigate.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_press.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_screenshot.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_scroll.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_select.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_snapshot.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_tabs.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_type.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_upload.py` | none - one-line browser forwarder
- `src/agent_guest/mcp_tools/browser_wait.py` | none - one-line browser forwarder
- `src/agent_cli/pg.py` | GU-33
- `src/agent_cli/keys.py` | none - signed text formats
- `src/agent_cli/account_login.py` | GU-32, GU-36
- `src/agent_cli/store.py` | none - exception type only
- `src/agent_cli/a38_review.py` | GU-31
- `src/agent_cli/a38_errors.py` | none - exception types only
- `src/agent_cli/local_ci.py` | none - report block parsing
- `src/agent_cli/readme_only.py` | GU-31
- `src/agent_cli/object_ids.py` | none - format: the shape of a commit ID
- `native/opaque/agent_opaque.pyi` | none - cryptography binding only

## Items

### GU-01  The tool set of a session is baked into the golden, in four copies
- where: `src/agent_guest/policy.py` `Policy.evaluate` (353); `src/agent_guest/driver.py` `ClaudeCodeDriver.argv` (97); `src/agent_guest/sandbox/settings.py` `build_settings` (179)
- names: `agent_guest.policy:PLATFORM_TOOLS`, `agent_guest.policy:ORCHESTRATOR_TOOLS`, `agent_guest.policy:FILE_TOOLS`, `agent_guest.policy:Policy.evaluate`, `agent_guest.driver:TOOLS`, `agent_guest.driver:DISALLOWED_TOOLS`, `agent_guest.driver:ClaudeCodeDriver.argv`, `agent_guest.sandbox.settings:MCP_TOOLS`, `agent_guest.sandbox.settings:FILE_TOOLS`, `agent_guest.sandbox.settings:ALLOWED_TOOLS`,
  `agent_guest.sandbox.settings:DENIED_TOOLS`
- kind: policy-check, local-state
- decides: which tools a session is offered and which calls the PreToolUse hook allows (rules 1 and 2).
- inputs: constants of the guest version in the VM's golden; the tool name.
- hub knows today: the outcome only (`session.hook` records, `hook.denied` audit); no place in `src/agent_hub` was found that holds or sends the tool list.
- two devices differ: two goldens with different lists give sessions of the same task different tools; a tool the hub documents is denied (`tool_forbidden`) on an older VM.
- verdict: moves
- why: the hub should send the session's tool set with the session start (allowed platform tools, file tools, denied tools); the guest keeps the enforcement (hook, command line, managed settings) and only applies the list.
- adr538: none
- risk: high

### GU-02  WebSearch is allowed by the model access kind
- where: `src/agent_guest/policy.py` `WEB_SEARCH_ACCESS` (120); `src/agent_guest/driver.py` `ClaudeCodeDriver.argv` (101); `src/agent_guest/control_routes/hooks.py` `_web_search` (136)
- names: `agent_guest.policy:WEB_SEARCH_ACCESS`, `agent_guest.policy:WEB_SEARCH_TOOL`, `agent_guest.driver:ClaudeCodeDriver.argv`, `agent_guest.control_routes.hooks:_web_search`, `agent_guest.sessions:SessionManager.access`
- kind: policy-check, choose
- decides: whether a session gets the agent program's own web search (access `api_key` or `subscription` yes, `platform` no).
- inputs: `model.access` of the session start (kept in the session's meta file), the profile.
- hub knows today: the inputs (the access comes from the runner's provisioning); not the rule and not the result.
- two devices differ: a guest with another rule offers or denies web search for the same access; after P3 the central relay picks the access, so the guest's stored access can be wrong.
- verdict: moves
- why: the hub (with the relay, which knows the access it uses) should send "web search: yes/no" as part of the tool set of GU-01.
- adr538: none (P3 changes who knows the access; it does not move this rule)
- risk: medium

### GU-03  Rights by profile name
- where: `src/agent_guest/profiles.py` `disallowed_tools` (57), `writes_files` (45); `src/agent_guest/harness.py` `Audience.roles`; `src/agent_guest/control_routes/hooks.py` `pre_tool_use` (202)
- names: `agent_guest.profiles:NO_WEB_SEARCH`, `agent_guest.profiles:ORCHESTRATOR_WITHHELD`, `agent_guest.profiles:ORCHESTRATOR_READS`, `agent_guest.profiles:ORCHESTRATOR_LOOKUPS`, `agent_guest.profiles:ORCHESTRATOR_TOOLS`, `agent_guest.profiles:TOOL_TYPES`, `agent_guest.profiles:BROWSER_INPUT`, `agent_guest.profiles:_typed`, `agent_guest.profiles:FILE_WRITE_TOOLS`,
  `agent_guest.profiles:disallowed_tools`, `agent_guest.profiles:writes_files`, `agent_guest.profiles:withheld`, `agent_guest.harness:ANALYSIS_PROFILE`, `agent_guest.harness:ORCHESTRATOR_PROFILE`, `agent_guest.harness:TASK_ORCHESTRATOR_BRIEF_NAME`
- kind: policy-check, local-state
- decides: what the profiles named `analysis` and `orchestrator` may not do (`analysis`: no web search; `orchestrator` since ADR-912: no file tool that writes, no question tool, of the platform tools without a type only its five reads of tasks and its three operation tools), which tool name or prefix stands for which operation type or right (the contract's `tools` map,
  with the right `browser.input` for the browser tools that act in a page, ADR-912), and which role rules the harness file gets.
  The orchestrator session of ADR-1012 is no longer recognised by name (second review of #1012, rule E-76): the hub sends `withheld_tools` (`Edit`, `NotebookEdit`, `Write`) and `brief` (`orchestrator_session`) with the profile (`contracts/common.json#/$defs/device_agent_profile`, filled from `agent_hub.profiles.model.APPLIED`), and the guest withholds the file tools that write
  from a profile naming one (`withheld`, `writes_files`) and gives the rules of the role `orchestrator` to a main session with the brief, whatever the profile's name.
  The runner sends both only to a guest with the change `ADR-1012-tools`; a guest with `ADR-1012-guest` still recognises `task_orchestrator` by its name, one before it withholds nothing (hub and runner still refuse every type outside the profile).
- inputs: `profile.name`, `profile.operations`, `profile.withheld_tools` and `profile.brief` of the session start; `depth`.
- hub knows today: the inputs (the profile); the module text says the guest is "the third of three checks (hub, runner, guest)", the hub's copy of the name-based rules was not located in this group.
- two devices differ: a rights difference: the same profile hides different tools on two goldens (since ADR-912 an older golden withholds the orchestrator's lookups, file reads, web search and browser, a newer one offers them, and an older golden offers the browser input tools to a profile with `browser.open` but without `browser.input`);
  a new profile name the hub knows has no rule in an older guest and gets every tool.
- verdict: moves
- why: the hub should send the explicit lists (withheld tools, writes allowed, harness block) with the profile; the guest then has no rule keyed on a profile name.
  Done for the orchestrator session of ADR-1012 (`withheld_tools`, `brief`); `analysis` and the hosted `orchestrator` are still keyed on their names.
- adr538: none
- risk: high

### GU-04  Path rules and protected names
- where: `src/agent_guest/policy.py` `Policy._paths` (373), `Policy._check_write` (405); `src/agent_guest/files.py` `path_ok` (165); `src/agent_guest/sandbox/settings.py` `EDIT_DENIED_PATHS` (105)
- names: `agent_guest.policy:Policy._paths`, `agent_guest.policy:Policy._check`, `agent_guest.policy:Policy._check_write`, `agent_guest.policy:resolve`, `agent_guest.policy:PROTECTED_DIRS`, `agent_guest.policy:PROTECTED_FILES`, `agent_guest.policy:MAX_SYMLINKS`, `agent_guest.files:PROTECTED`, `agent_guest.files:path_ok`, `agent_guest.sandbox.settings:EDIT_DENIED_PATHS`,
  `agent_guest.sandbox.settings:READ_DENIED_PATHS`
- kind: policy-check
- decides: whether a file tool call stays inside the workspace, and which names (the agent program's instruction and configuration files, `.git`, `.gitconfig`) are never written, imported or exported.
- inputs: the tool input, the real file system of the session (symlinks, hard links).
- hub knows today: the outcome (deny rule number, never the path).
- two devices differ: another protected-name list changes what an import leaves out and what a session may write; recoverable.
- verdict: stays
- why: only the guest, as root inside the VM, can resolve the session's symlinks; this is layer 1 of the sandbox.
  The name list is a contract value (`ops/rules.json`) and should be read from the contract, not kept as a second constant.
- adr538: none
- risk: low

### GU-05  AskUserQuestion is denied
- where: `src/agent_guest/policy.py` `evaluate`; `src/agent_guest/questions.py` `ASK_REFUSED`
- names: `agent_guest.policy:ASK_TOOL`, `agent_guest.questions:ASK_REFUSED`
- kind: policy-check
- decides: that a session's `AskUserQuestion` is denied, a main session's with the sentence that says what to do instead (ADR-2911).
- inputs: the tool name, the session's depth.
- hub knows today: the audit `hook.denied`.
- two devices differ: an older guest whose start held no question rule passes the question on as an operation, which the hub refuses.
- verdict: stays
- why: only the hook inside the VM sees the tool call; the hub refuses the operations that ask by itself.
- adr538: none
- risk: low

### GU-06  The guest's local rejection of an operation is binding
- where: `src/agent_guest/mcp_tools/request_operation.py` `local_check` (65), `request_operation` (110-113); `src/agent_guest/mcp_tools/dfx_debug.py` `dfx_debug` (76); `src/agent_guest/control_routes/pending.py` `create` (55-68); `src/agent_guest/profiles.py` `refusal` (76)
- names: `agent_guest.mcp_tools.request_operation:local_check`, `agent_guest.mcp_tools.request_operation:known_types`, `agent_guest.control_routes.pending:create`, `agent_guest.profiles:refusal`, `agent_guest.profiles:operations`
- kind: policy-check, admit, local-state
- decides: that an operation is rejected (`unknown_type`, `params_invalid`, `rights_denied`) before the hub sees it as a request; the module text calls this "binding for the runner", which records it as rejected and never executes it.
- inputs: `contracts/ops/INDEX.json` and the parameter schemas of the golden; the profile's operation list.
- hub knows today: the outcome (a rejected operation is registered); the hub's own limits per type are in `src/agent_hub/operations/limits.py`.
- two devices differ: an operation type or parameter the hub added is `unknown_type` or `params_invalid` in a VM from an older golden; the same request works on another device.
- verdict: moves
- why: the hub's contract should be authoritative: the local check should be a hint, or the hub should send the contract version the guest checks against.
  The `rights_denied` part only applies the operation list it was sent and can stay.
- adr538: P7 goes the other way (section 4a moves the runner's formal checks into the guest); a work package must settle which contract version the guest checks against.
- risk: medium

### GU-07  Rate limit of the platform read tools
- where: `src/agent_guest/mcp.py` `ReadLimiter.take` (151), `McpServer.call` (405)
- names: `agent_guest.mcp:ReadLimiter`, `agent_guest.mcp:READ_BURST`, `agent_guest.mcp:READ_RATE`, `agent_guest.mcp:MAX_BUCKETS`, `agent_guest.mcp:WRITE_TOOLS`, `agent_guest.mcp:McpServer.call`, `agent_guest.mcp:McpServer.refused`
- kind: admit, threshold
- decides: how many platform reads a session may make (burst 120, then 2 per second) and when a read is refused `rate_limited`.
- inputs: the guest's own token bucket per session, in the memory of the API process.
- hub knows today: the outcome (the first `platform.refused` of a stretch); not the limit.
- two devices differ: different quotas per guest version; a restart of the API process resets the bucket.
- verdict: moves
- why: the hub should set the read quota per session (sent with the session start, or counted by the party that answers the reads); the guest keeps only a bound that protects its own memory.
- adr538: none (P7 moves the answering of the read tools to the central executor, which could then count them)
- risk: medium

### GU-08  Limit of failed session-token checks
- where: `src/agent_guest/authguard.py` `AuthGuard.fail` (57); `src/agent_guest/control.py` `_resolve` (198)
- names: `agent_guest.authguard:LIMIT`, `agent_guest.authguard:WINDOW_SECONDS`, `agent_guest.authguard:MAX_KEYS`, `agent_guest.authguard:AuthGuard.fail`
- kind: threshold, admit
- decides: after 10 failed token checks of one UID in 60 s every further one is answered `429`.
- inputs: failures per connecting UID.
- hub knows today: the outcome (`guest.error auth_failed` / `auth_rate_limited`).
- two devices differ: only the speed of token guessing inside one VM differs.
- verdict: stays
- why: an interlock that protects the sessions of one VM from each other; it refuses loudly and reports.
- adr538: none
- risk: low

### GU-09  Enforcement of the model allow-list and the turn gate
- where: `src/agent_guest/gateway.py` `Gateway._admit` (774), `Gateway._turn` (697), `Gateway._gate` (708), `Gateway._window_answer` (724), `UsageMeter._window_event` (434), `window_body` (531), `can_act` (541); `src/agent_guest/control_routes/turns.py` `check` (84), `compaction` (93); `src/agent_guest/hook_addons/compaction.py` `handle` (24)
- names: `agent_guest.gateway:Gateway._admit`, `agent_guest.gateway:Gateway._turn`, `agent_guest.gateway:Gateway._gate`, `agent_guest.gateway:Gateway._window_answer`, `agent_guest.gateway:window_body`, `agent_guest.hook_addons.compaction:handle`, `agent_guest.control_routes.turns:compaction`, `agent_guest.gateway:can_act`, `agent_guest.catalog:ModelPolicy.context_window`,
  `agent_guest.control_routes.turns:check`, `agent_guest.codex_stdio:COMPACTION_SECONDS`
- kind: admit
- decides: refuses a model outside the list sent (`model_not_allowed`) and a tool-capable request outside a confirmed turn (`turn_unconfirmed`); in the compaction window between `PreCompact` and `PostCompact` it forwards such a request with `tool_choice` `none` instead and passes its answer on only without a tool call (ADR-064 section 1a, 2026-12-11: the same security gate, which fails closed;
  no new decision).
  The fact `context_overflow` (`overflow_of`) is only measured and reported: nothing on the device acts on it, the hub decides (`agent_hub.sessions.overflow`).
  The second program's route (`relay_gateway._in_window`) holds the same gate; there only the program's request for a summary passes, while the guest itself runs the shortening a person asked for, at most `codex_stdio.COMPACTION_SECONDS` (ADR-064 section 1b): a bound of the same gate, which only closes it.
- inputs: `models_allowed` of the provisioning; the session state `working`; the compaction window of the hooks; for the second program the running shortening (`SessionManager.shortening`).
- hub knows today: the inputs (the allow-list comes from the runner's catalog) and the outcome (`usage` record with the status).
- two devices differ: none by rule; the list is sent.
- verdict: stays
- why: carries out the list it was given; the turn gate depends on state only the guest has (the hook accepted a prompt, the compaction hooks) and on each model request and answer, which only the gateway sees (ADR-820 section 3: a physical necessity of the device; the gate enforces a security rule, it chooses nothing the hub could).
- adr538: P3 keeps this role in the guest
- risk: low

### GU-10  The daily budget is decided from the guest's own estimate
- where: `src/agent_guest/catalog.py` `ModelPolicy.within_budget` (47); `src/agent_guest/gateway_credentials.py` `_renewed` (177), `CredentialStore.charge` (208); `src/agent_guest/gateway.py` `Gateway._admit` (774), `_drain` (1001)
- names: `agent_guest.catalog:ModelPolicy.within_budget`, `agent_guest.catalog:Budget`, `agent_guest.gateway_credentials:_renewed`, `agent_guest.gateway_credentials:CredentialStore.charge`, `agent_guest.gateway_credentials:CredentialStore.journaled`, `agent_guest.gateway_credentials:MAX_CHARGES`, `agent_guest.gateway:_drain`
- kind: estimate, measure-decide, admit, local-state
- decides: whether the organization's daily budget is used up (`429 budget_exceeded`), from `spent_usd` of the last provisioning plus the cost this API process observed since, with a carry rule across renewals; and that an abandoned platform answer is read to its end so its cost counts.
- inputs: `budget {usd_per_day, spent_usd, journal_through}` from the runner; `usage.cost` of the provider's answers; the charges in memory.
- hub knows today: the hub counts the spending (the `usage` records reach it through the runner's outbox) and the runner adds its own uncounted part (`src/agent_runner/model/uncounted.py`); hub, runner and guest each hold a different lower bound of the same number.
- two devices differ: every guest holds only its own uncounted cost: sessions of one organization on two devices each refuse at a different moment, and both can spend past the limit until the hub's count returns; a restart of the API process loses the observed part.
- verdict: moves
- why: with the central relay every request of every session passes one place: the relay should decide the budget and answer `budget_exceeded`; the lower-bound arithmetic in the guest is then not needed.
- adr538: P3, in part: section 3 lets the relay read usage, but its first bullet still leaves "budget" with the gateway in the VM; a work package must say that the decision moves.
- risk: high

### GU-11  Classifying a provider refusal as "model not in plan"
- where: `src/agent_guest/gateway.py` `refusal_of` (237), `UsageMeter.finish` (393)
- names: `agent_guest.gateway:MODEL_REFUSALS`, `agent_guest.gateway:MODEL_NOT_IN_PLAN`, `agent_guest.gateway:refusal_of`
- kind: policy-check
- decides: that a provider error whose message contains one of five phrases means the subscription does not cover the model (not a used-up quota).
- inputs: the text of the provider's error answer.
- hub knows today: the outcome (`usage.refusal`); the runner acts on it (`src/agent_runner/model/fallback.py`).
- two devices differ: a guest with an older phrase list reports a quota exhaustion where another reports a plan refusal, so the fallback differs.
- verdict: moves
- why: ADR-538 section 3 says the relay reads "usage, refusals and exhaustion" from the answer; the phrase list belongs there.
- adr538: P3
- risk: medium

### GU-12  Shaping the request to the provider
- where: `src/agent_guest/gateway.py` `Gateway._call` (674), `Gateway._send` (788); `src/agent_guest/gateway_credentials.py` `Credential.upstream_headers` (97), `parse_credential` (123); `src/agent_guest/api_routes/model.py` `count_tokens` (49)
- names: `agent_guest.gateway:ROUTING_FIELDS`, `agent_guest.gateway:FORWARDED_QUERY`, `agent_guest.gateway_credentials:OAUTH_BETA`, `agent_guest.gateway_credentials:STRIPPED_HEADERS`, `agent_guest.gateway_credentials:RESERVED_HEADERS`, `agent_guest.gateway_credentials:Credential.upstream_headers`, `agent_guest.gateway_credentials:parse_credential`
- kind: policy-check
- decides: which body fields and query parameters a session may not send (provider routing), which headers are removed, that a subscription gets an extra beta header, and that `count_tokens` writes no usage.
- inputs: the request of the session; the access kind of the credential.
- hub knows today: nothing of these rules.
- two devices differ: a provider change (a new routing field, a new beta header) is handled on one golden and not on another.
- verdict: moves
- why: after P3 the relay is the only party that talks to a provider and injects the credential, so the provider-specific rules belong there; the guest can keep refusing routing fields as a second check.
- adr538: P3
- risk: medium

### GU-13  Waiting for a missing credential
- where: `src/agent_guest/gateway.py` `Gateway._await_credential` (815), `Gateway._take_over` (839)
- names: `agent_guest.gateway:CREDENTIAL_WAIT_SECONDS`, `agent_guest.gateway:CREDENTIAL_REPORT_SECONDS`, `agent_guest.gateway:CREDENTIAL_POLL_SECONDS`, `agent_guest.gateway:CREDENTIAL_WAITERS`, `agent_guest.gateway:Gateway._await_credential`, `agent_guest.gateway:Gateway._take_over`
- kind: retry-policy, threshold
- decides: how long a model request is held without a credential (22 s), how often `credential_missing` is reported (every 10.5 s) and how many requests may wait (4) before `503`.
- inputs: none from outside; the values are tuned to the runner's cooldown of 10 s (`agent_runner.model.gateways.COOLDOWN_S`, named in the docstring).
- hub knows today: the outcome (`guest.error credential_missing`).
- two devices differ: a runner with another cooldown and a guest with these constants miss each other; the turn ends with an API error.
- verdict: moves
- why: the two timers are one policy held in two places: the party that provisions (after P3 the grant of the central executor) should send the wait and report interval with the provisioning.
  Unsure whether "removed" fits better: that depends on how P3 renews a grant.
- adr538: P3 (touches the provisioning path)
- risk: low

### GU-14  Capacity bounds of the API process
- where: `src/agent_guest/capacity.py` `connections` (52); `src/agent_guest/gateway.py` `Gateway.forward` (605); `src/agent_guest/server.py` `ApiHttpServer.process_request` (71); `src/agent_guest/hooks.py` `handle` (617); `src/agent_guest/routing.py` `parse_json` (186)
- names: `agent_guest.capacity:MIB_PER_CONNECTION`, `agent_guest.capacity:CONNECTION_FLOOR`, `agent_guest.capacity:connections`, `agent_guest.capacity:handlers`, `agent_guest.capacity:model_requests`, `agent_guest.gateway:MAX_MODEL_REQUESTS`, `agent_guest.server:MAX_CONNECTIONS`, `agent_guest.server:MAX_HANDLERS`, `agent_guest.server:HANDLER_TIMEOUT`, `agent_guest.hooks:WORKERS`,
  `agent_guest.routing:LARGE_PARSES`
- kind: measure-decide, admit
- decides: how many connections, handlers, model requests and large parses the process takes; beyond them a request gets `529` or the closed hook answer.
- inputs: the VM's memory and open-file limit, measured at start.
- hub knows today: nothing (a `529` shows only as a `usage` status).
- two devices differ: VMs of different size take different loads; that is the intent.
- verdict: stays
- why: protects the memory and file descriptors of this VM; only the VM can measure them.
- adr538: none
- risk: low

### GU-15  Why a session ended is classified in the guest
- where: `src/agent_guest/sessions.py` `SessionManager._ended` (1004-1044), `LinuxSystem.oom_killed` (275), `LinuxSystem.vm_out_of_memory` (297)
- names: `agent_guest.sessions:SessionManager._ended`, `agent_guest.sessions:START_WINDOW_SECONDS`, `agent_guest.sessions:SANDBOX_EXIT`, `agent_guest.sessions:LinuxSystem.oom_killed`, `agent_guest.sessions:LinuxSystem.vm_out_of_memory`, `agent_guest.sessions:OOM_RESULT`
- kind: measure-decide, threshold
- decides: the reason of a failed session: `sandbox_failed` (exit 126), `oom`, `agent_start_failed` (ended within 10 s), `agent_exited`; and that a kill for a memory shortage of the whole VM counts as `agent_exited`.
- inputs: the exit status of the pane, the elapsed time, the cgroup's `memory.events`, the kernel log.
- hub knows today: the outcome (the reason); the hub then decides from it: `src/agent_hub/sessions/recovery.py` (`CAUSES`, a new attempt for `agent_exited`) and `src/agent_hub/contexts/start_failures.py` (a restored checkpoint is marked for `agent_start_failed`).
- two devices differ: a guest with another start window or without the VM-shortage rule reports another reason for the same event; the hub then retries the instruction or not, and blames a checkpoint or not.
- verdict: moves
- why: the guest should report the facts it alone can measure (exit code, seconds since start, OOM of the unit, OOM of the VM); the hub should map them to the reason, because the hub's recovery depends on that mapping.
- adr538: none
- risk: medium

### GU-16  Restarting an agent that did not list the platform tools
- where: `src/agent_guest/delivery.py` `Delivery._watch` (716), `Delivery._tools_missing` (732); `src/agent_guest/config.py` `load_config` (137); `src/agent_guest/sessions.py` `SessionManager.restart` (837)
- names: `agent_guest.delivery:TOOLS_SECONDS`, `agent_guest.delivery:TOOLS_RESTARTS`, `agent_guest.delivery:Delivery._tools_missing`, `agent_guest.delivery:READY_SECONDS`, `agent_guest.config:DEFAULTS` (`TOOLS_SECONDS`, env `AGENT_GUEST_TOOLS_SECONDS`), `agent_guest.config:MAX_TOOLS_SECONDS`, `agent_guest.sessions:SessionManager.restart`
- kind: retry-policy, threshold, local-state
- decides: after 25 s without the agent's `tools/list` the agent is started again with a new token, at most twice; then the session ends `agent_start_failed`.
- inputs: the tools mark of the current run; a counter in memory per control process (a restart of the control process resets it).
- hub knows today: the outcome (`guest.error tools_unavailable`, the final state).
- two devices differ: another wait or count gives a failed session on one device and a working one on another; the value must stay inside the runner's 120 s limit for `agent_starting`, a second timer on the other side.
- verdict: moves
- why: number and wait of start attempts are a start policy; the hub (through the runner) should send them with the session start and own the matching 120 s limit.
  The guest keeps the mechanic (stop unit, new token, relaunch).
- adr538: none
- risk: medium

### GU-17  Prompt delivery into the terminal: what can be typed, withdrawal
- where: `src/agent_guest/delivery.py` `Delivery.deliver` (424), `Delivery._wait_ready` (526), `Delivery._drop` (499), `Delivery._refuse` (659), `deliverable` (251)
- names: `agent_guest.delivery:deliverable`, `agent_guest.delivery:WITHDRAWN_SECONDS`, `agent_guest.delivery:INTERRUPT_SETTLE_SECONDS`, `agent_guest.delivery:Delivery._drop`, `agent_guest.delivery:Delivery._again`
- kind: retry-policy, threshold, policy-check, fallback
- decides: the terminal mechanics of a delivery: that text starting with `!` or `/name` or holding control characters cannot be typed into the agent program, the settle time after an interrupt, and that a prompt held for a session that was suspended meanwhile is withdrawn so the runner hands it over again.
  A held continuation of an early stop is refused instead, so the hub's next listing hands it over anew (#2335).
  The waits, the retry count and the refusal after them are GU-34.
- inputs: the session state, the screen of the pane, the journal; the 1.5 s settle time is tuned to the runner's pause-then-suspend (`agent_runner.billing.pause`, `agent_runner.model.fallback`).
- hub knows today: the outcome (`prompt_accepted`, `prompt_refused delivery_failed`).
- two devices differ: a prompt the hub accepted is refused on one guest version and delivered on another (the `!` and `/` rule is visible to the person); the silent withdrawal only works with a runner that hands the prompt over again.
- verdict: stays
- why: only the guest can drive and read the terminal of the agent program, and the rules follow the behaviour of the agent program's version in that golden.
  The hub could refuse an undeliverable prompt text on entry, so the person learns it before the task starts.
- adr538: none
- risk: low

### GU-18  Text typed into the pane is accepted as a turn without author
- where: `src/agent_guest/prompts.py` `PromptRegistry.decide` (123-167); `src/agent_guest/control_routes/prompts.py` `check` (60)
- names: `agent_guest.prompts:PromptRegistry.decide`, `agent_guest.prompts:normalise`, `agent_guest.delivery:delivering`, `agent_guest.delivery:withdrawn`
- kind: admit
- decides: whether a submitted prompt starts a turn: a registered one with its author; any other text as a turn of no platform prompt (KONZEPT E-52); refused only while the guest itself types or for a just-failed prompt.
- inputs: the registry of prompts the runner registered; the delivery state.
- hub knows today: the outcome (`prompt_accepted` with a prompt ID the hub does not know); the rule E-52 is the owner's.
- two devices differ: a guest from before E-52 refuses typed text; recoverable.
- verdict: stays
- why: the decision must be given inside the hook timeout by the party that sees the pane; it applies a rule the hub's side already made.
- adr538: none (P7 moves the check of a prompt's author signature, not this hook)
- risk: low

### GU-19  Fail-closed hooks end the session
- where: `src/agent_guest/hooks.py` `handle` (617), `_Answer.take` (572), `_hook_failed` (227), `_late` (685), `_again` (411); `src/agent_guest/control_routes/turns.py` `hook_failed` (109); `src/agent_guest/sessions.py` `SessionManager.fail_running` (1118)
- names: `agent_guest.hooks:DECISION_SECONDS`, `agent_guest.hooks:ANSWER_MARGIN_SECONDS`, `agent_guest.hooks:ROUTER_SECONDS`, `agent_guest.hooks:TURN_RETRY_SECONDS`, `agent_guest.hooks:TURN_RETRY_BUDGET_SECONDS`, `agent_guest.hooks:LATE_MARGIN_SECONDS`, `agent_guest.hooks:closed_answer`, `agent_guest.hooks:_hook_failed`, `agent_guest.control_routes.turns:hook_failed`,
  `agent_guest.sessions:SessionManager.fail_running`
- kind: threshold, retry-policy, fallback
- decides: that a hook decision not ready in 8 s is answered closed (deny / block), and that a decision hook whose state is unknown ends the session `failed` with `hook_unavailable`.
- inputs: the guest's own timing against the agent program's 15 s hook timeout.
- hub knows today: the outcome (`guest.error hook_handler_failed`, the final state and reason).
- two devices differ: only how often an overloaded VM ends a session.
- verdict: stays
- why: a last-line interlock inside the VM: the agent program must never act without a decision, the times follow its hook timeout, and the guest refuses loudly and reports.
- adr538: none
- risk: low

### GU-20  The guest deletes ended sessions on its own schedule
- where: `src/agent_guest/sessions.py` `SessionManager.cleanup` (1278), `released_at` (1254), `short_of_disk` (1269), `saved` (1233), `cleanup_loop` (1354); `src/agent_guest/control_routes/context.py` `export_context` (76-111)
- names: `agent_guest.sessions:RETENTION_SECONDS`, `agent_guest.sessions:SAVED_GRACE_SECONDS`, `agent_guest.sessions:PRESSURE_SETTLE_SECONDS`, `agent_guest.sessions:DISK_PRESSURE_FREE_FRACTION`, `agent_guest.sessions:CLEANUP_INTERVAL_SECONDS`, `agent_guest.sessions:SessionManager.cleanup`, `agent_guest.sessions:SessionManager.released_at`, `agent_guest.sessions:SessionManager.short_of_disk`,
  `agent_guest.sessions:SessionManager.saved`
- kind: schedule, threshold, measure-decide, local-state
- decides: when the directories, user and harness file of an ended session are removed: a subagent at once; a main session 1 h after an export that began after its end, 15 min under disk pressure (below 30 % free), 7 days in any case; every minute.
- inputs: the guest's own record that an export was handed out to its last byte, the free disk it measures, its own clock.
- hub knows today: nothing; the runner knows whether it holds the final checkpoint, the guest infers it.
  Two constants copy runner values: 900 s from the runner's checkpoint retry window, 0.3 from its default `VM_DISK_FREE_MIN_MIB`.
- two devices differ: a runner with another retry window or disk threshold than the guest assumes makes the guest delete before a failed checkpoint was taken again (lost final state), or the placement closes a VM the guest would have freed.
- verdict: moves
- why: the party that holds the final state should say "session X is saved, remove it" (and the hub decides the retention after the end); the guest then needs no inference and no copied constants and keeps only the refusal to delete a live session.
- adr538: none
- risk: medium

### GU-21  Housekeeping thresholds of the guest journal and stagings
- where: `src/agent_guest/journal.py` `Journal.prune` (353), `Journal.prune_pending` (361); `src/agent_guest/control.py` `ControlService._prune_loop` (363); `src/agent_guest/contexts.py` `prune` (775)
- names: `agent_guest.journal:RETENTION_SECONDS`, `agent_guest.journal:PENDING_SECONDS`, `agent_guest.journal:Journal.prune_pending`, `agent_guest.control:PRUNE_SECONDS`, `agent_guest.contexts:STAGE_TTL_SECONDS`, `agent_guest.contexts:MAX_STAGE_BYTES`
- kind: schedule, threshold
- decides: acknowledged journal records leave after 24 h; a pending call unanswered for 1 h is expired (`pending_expired`, a later answer is refused `not_found`); a staged context unused for 6 h is deleted.
  A read or work VM call unanswered at the end of its tool's only wait is ended then (`pending_unanswered`).
- inputs: the guest's clock.
- hub knows today: the outcome of an expiry (`guest.error pending_expired`).
  It also knows the end of a call at its wait (`guest.error pending_unanswered`).
- two devices differ: a long operation answered after the expiry is lost for the MCP call on one guest and not on another; the session still learns it through `operation.finished`.
- verdict: stays
- why: it frees the VM's own disk and only removes what the runner acknowledged or what timed out long after its caller left.
  The 1 h and 6 h values are policy-like; if a work package sends per-session parameters anyway (GU-25), they can travel with them.
- adr538: none
- risk: low

### GU-22  "Open the draft pull request now" is decided from a per-VM record
- where: `src/agent_guest/draftpr.py` `observe` (226), `event` (251), `_first` (169), `checkout_repo` (108), `seed` (208), `known` (221); `src/agent_guest/sessions.py` `SessionManager._ready` (1072); `src/agent_guest/hook_addons/draft_pr.py` `written` (39); `src/agent_guest/mcp_tools/request_operation.py` `draft_kind` (127)
- names: `agent_guest.draftpr:observe`, `agent_guest.draftpr:event`, `agent_guest.draftpr:_first`, `agent_guest.draftpr:checkout_repo`, `agent_guest.draftpr:seed`, `agent_guest.draftpr:known`, `agent_guest.draftpr:FLAG_MINUTES`, `agent_guest.draftpr:INSTRUCTION`,
  `agent_guest.sessions:SessionManager._ready`, `agent_guest.hook_addons.draft_pr:written`, `agent_guest.mcp_tools.request_operation:draft_kind`
- kind: measure-decide, local-state
- decides: whether a write or commit is the first change of a repository without a known pull request of the task, and then tells the session and journals `session.pr_missing`.
- inputs: the written path, the answers of `github.commit` and `github.create_pull_request` this guest saw, the repositories the start's `pull_repos` names (the hub's open core pull requests of the task, guest change `PULL-REPOS`, added by `seed` in `_ready`'s journal transaction for a create and a resume alike), a record per task in `guest_meta` of this VM.
- hub knows today: the hub decides the visible "no PR" mark itself from its pull-request links (`src/agent_hub/sessions/rows.py`, `NO_PR_AFTER`); the guest's record is, by its own docstring, "no copy of the hub's pull-request links", and `FLAG_MINUTES` copies the hub's ten minutes into the notice text.
- two devices differ: since `PULL-REPOS` a task that moves to another VM or device knows the open core pull requests the hub named with the start.
  It is still told again for a pull request opened elsewhere after that start, for one that was merged, for one of a repository outside the hub's core list (the hub's opaque links name no repository).
  If the hub's ten minutes change, the text the session reads is wrong.
- verdict: moves
- why: the hub knows the task's pull requests: the guest should only report "repository X was changed"; the hub decides whether the session is told and sends the notice (like a ping), with its own number of minutes.
- adr538: none (P4 moves the GitHub operations whose answers feed this record)
- risk: medium

### GU-23  The "an instruction waits" notice
- where: `src/agent_guest/waiting.py` `notice` (64); `src/agent_guest/hook_addons/instruction_waiting.py` `handle` (17)
- names: `agent_guest.waiting:notice`, `agent_guest.waiting:REPEAT_SECONDS`, `agent_guest.waiting:INSTRUCTION`
- kind: schedule
- decides: that a working main session with an unused prompt registration is told to end its turn, again every 60 s; a subagent is never told.
- inputs: the prompt registry (filled by the runner), the session's depth, memory of the control process.
- hub knows today: the input (the runner handed the prompt over); not that the session was told.
- two devices differ: a guest without this notice lets a turn run for hours over a waiting instruction.
- verdict: stays
- why: the trigger is the registration the hub's side sent; only the hook path inside the VM can put a text into the next tool answer.
  The 60 s and the subagent rule could be sent as parameters; alone that is not worth a work package.
- adr538: none
- risk: low

### GU-24  The session rules text comes from the golden
- where: `src/agent_guest/harness.py` `load_rules` (227), `render` (260); `src/agent_guest/sessions.py` `SessionManager._prepare` (534), `_note` (1441), `notice_keys` (1448)
- names: `agent_guest.harness:RULES_FILE`, `agent_guest.harness:load_rules`, `agent_guest.harness:render`, `agent_guest.harness:MAX_CONTEXT_CHARS`, `agent_guest.harness:MAX_PERSONAL_RULES_CHARS`, `agent_guest.harness:CHANGED_SENTENCE`, `agent_guest.sessions:RESUMED_SENTENCE`, `agent_guest.sessions:CONTINUED_SENTENCE`, `agent_guest.sessions:notice_keys`
- kind: local-state, fallback
- decides: which platform rules (`/opt/agent-guest/harness/RULES.md` of the image) a session is started with; which sentence a resumed or restored session is told when the runner sent none.
- inputs: the file of the golden; the runner's `context_markdown`, `personal_rules`, `restore.note`.
- hub knows today: the outcome (`harness_version`, the SHA-256 of the file, in `session.state`).
- two devices differ: sessions of the same task, or a main session and its subagent on another device, work under different rules while goldens of two versions run; visible in how the agent behaves.
- verdict: moves
- why: the hub should deliver the platform rules text (or at least the version every session must use) with the session start, as the organization, workgroup and personal levels already arrive in the request; the golden keeps a copy only as the version it reports.
- adr538: P4 moves the personal rules and the GitHub login line to the central executor, not the platform rules file
- risk: high

### GU-25  Default and fixed resource limits of a session unit
- where: `src/agent_guest/sandbox/unit.py` `properties` (180), `RESOURCES` (78); `src/agent_guest/sessions.py` `SessionManager._command` (771-779)
- names: `agent_guest.sandbox.unit:RESOURCES`, `agent_guest.sandbox.unit:SWAP_MAX`, `agent_guest.sandbox.unit:RUNTIME_MAX`, `agent_guest.sandbox.unit:FIXED_MODEL_ENV`, `agent_guest.sessions:STOP_TIMEOUT`
- kind: fallback, threshold
- decides: memory 4G, CPU 200 %, 256 tasks and runtime 8 h / 30 min as defaults (the request's `limits` override them in `_command`); and, never sent, the swap bound of 512M, three retries of the agent program against the gateway and the stop timeout of 10 s.
  `FIXED_MODEL_ENV` holds no model ID: the models of the agent's own Opus and Sonnet choice come from the hub (`decisions.default_models`, passed by the runner in the start's model environment, `DEFAULT_MODEL_KEYS`; decisions/CLI-355.md decision 9), and the guest sets none when none came.
- inputs: `limits` of the session start; the constants.
- hub knows today: the inputs it sends through the runner (memory, CPU, tasks, runtime); not the swap, retry and stop values.
- two devices differ: sessions get another swap bound or retry count by golden; the defaults matter only for the self-test.
- verdict: moves
- why: every limit of a session should come with the session start; the guest then needs no default table (the self-test can pass its own values).
- adr538: none
- risk: low

### GU-26  What becomes a file, hook or output event, and how often the workspace is scanned
- where: `src/agent_guest/limits.py` `FileLimits` (34), `HookLimits` (27); `src/agent_guest/scanner.py` `WorkspaceScanner._bounded` (774), `excluded_dir` (185); `src/agent_guest/control_routes/capture.py` `Capture._scan_pass` (368); `src/agent_guest/config.py` `load_config` (140)
- names: `agent_guest.limits:FileLimits`, `agent_guest.limits:HookLimits`, `agent_guest.scanner:EXCLUDED_DIRS`, `agent_guest.scanner:HASH_LIMIT`, `agent_guest.scanner:SCAN_SECONDS`, `agent_guest.scanner:RECONCILE_SECONDS`, `agent_guest.config:DEFAULTS` (`RECONCILE_SECONDS`, env `AGENT_GUEST_RECONCILE_SECONDS`), `agent_guest.control_routes.capture:SCAN_SHARE`, `agent_guest.hook_summary:MAX_TOOLS`,
  `agent_guest.transcript:MAX_TEXT`, `agent_guest.files:MAX_IMPORT_BYTES`, `agent_guest.files:MAX_EXPORT_BYTES`, `agent_guest.files:MAX_ENTRIES`
- kind: threshold, schedule, local-state
- decides: which file changes are reported singly, summarised or not at all (dependency directories, files over 10 MiB), how hook records are bundled (10 s), how long texts are cut, how often the workspace is walked (300 s, a device setting), and the size bounds of imports and exports.
- inputs: the constants; the setting `AGENT_GUEST_RECONCILE_SECONDS`; the CPU time of the last walk.
- hub knows today: the outcome (the events as they arrive).
- two devices differ: the same change shows as single events on one device and as a summary on another (no event carries a patch since the owner's decision of 2026-12-12); an import of 600 MiB fails on every guest alike.
- verdict: stays
- why: the bounds protect the memory, disk and CPU of the VM and of the journal the guest owns; the walk is the guest measuring its own disk.
  They are display bounds, not decisions about work.
  The one device setting should be the same on every device (a golden value, not an environment variable).
- adr538: none (P7 seals the records; the bounds stay with the guest)
- risk: low

### GU-27  The guest checks a runner request against what it sees
- where: `src/agent_guest/contexts.py` `settle` (373), `has_turn` (292), `waits_for_input` (320); `src/agent_guest/control_routes/control.py` `end_turn` (112), `interrupt` (83), `suspend` (99)
- names: `agent_guest.contexts:SETTLE_SECONDS`, `agent_guest.contexts:SETTLE_MAX_SECONDS`, `agent_guest.contexts:settle`, `agent_guest.contexts:has_turn`, `agent_guest.contexts:waits_for_input`, `agent_guest.control_routes.control:END_TURN_QUIET_SECONDS`, `agent_guest.control_routes.control:BUSY_MARK`, `agent_guest.control_routes.control:INTERRUPT_GAP_SECONDS`,
  `agent_guest.control_routes.control:SUSPENDABLE`, `agent_guest.control_routes.control:end_turn`
- kind: measure-decide, admit
- decides: that an export waits for a quiet transcript and refuses one without a complete turn; that `end_turn` is carried out only when the conversation was quiet for 60 s and the pane shows an input box; that a second interrupt within 2 s sends no key; that `suspend` works only from `idle` or `prompt_delivering`.
- inputs: the transcript file, the pane, the session state.
- hub knows today: the outcome (`state_conflict`, the state change).
- two devices differ: only how soon a stuck turn is ended; the runner retries.
- verdict: stays
- why: the runner orders, the guest verifies against physical facts only it can read (the transcript being written, the screen of the terminal) and refuses loudly otherwise.
- adr538: none
- risk: low

### GU-28  Hosting of the user's orchestrator tool: admission and end
- where: `src/agent_guest/orchestrator.py` `Orchestrator.keys` (366), `ended` (489), `check` (506), `_reload_when_idle` (427), `relay` (457)
- names: `agent_guest.orchestrator:Orchestrator.keys`, `agent_guest.orchestrator:Orchestrator._reload_when_idle`, `agent_guest.orchestrator:RELOAD_MAX_SECONDS`, `agent_guest.orchestrator:RELAY_WAIT_SECONDS`, `agent_guest.orchestrator:RUNNING_STATES`, `agent_guest.orchestrator:PAUSED_STATES`, `agent_guest.orchestrator:STATE_MAX_BYTES`
- kind: admit, local-state, schedule
- decides: one orchestrator per VM, only for a running main session (also one resumed and waiting in its terminal after a wake without input); that a stale record of another session is ended on the spot; when the agent is reloaded with the second tool server (once between turns, for at most 24 h).
- inputs: the guest's session states, the record in `guest_meta`.
- hub knows today: the pairing (the hub keeps the hosted orchestrator of a suspended session, per the docstring); not the guest's decision to delete the key.
- two devices differ: the guest deletes the key although the hub still counts the pairing as live (or the reverse); the person must pair again.
- verdict: stays
- why: the key exists only inside this VM under its own account, so only the guest can create and remove it; "one per VM" follows from the single state directory, and only the guest sees the moment its agent is idle.
  Ending the pairing from the guest's own view of the session was split off as RV-07 by Review 2.
- adr538: P4 (moves the state across a VM switch to the central executor; the admission and end rules are not named there)
- risk: low

### GU-29  Guest settings that switch a protection
- where: `src/agent_guest/config.py` `load_config` (120); `src/agent_guest/peer.py` `peer_uid` (60); `src/agent_guest/fault.py` `fault_mode` (37)
- names: `agent_guest.config:DEFAULTS` (`PEER_TABLE`, `FAULT_HOOKS`), `agent_guest.peer:peer_uid`, `agent_guest.fault:fault_mode`, `agent_guest.fault:guard_suppressed`, `agent_guest.fault:golden_test_mode`
- kind: local-state
- decides: an empty `AGENT_GUEST_PEER_TABLE` switches the binding of a session token to its UID off; `AGENT_GUEST_FAULT_HOOKS=open` in a TEST_MODE golden suppresses the fail-closed reaction.
- inputs: the environment of the two guest units (set in the image's unit files), `test_mode` of the golden's install record.
- hub knows today: nothing.
- two devices differ: a golden whose unit file lacks the peer table runs without the token binding; a TEST_MODE golden in production would run with open guards.
- verdict: stays
- why: both are properties of the image, read inside the VM; the hub names the image (WP-02), so nothing of this item moves.
  Two proposals for the plan that are no moves: the guest stand should report `test_mode` and whether the token binding is on, so the hub can refuse to place sessions on such a VM; and the binding should be on unless an explicit test value switches it off, so an omission fails closed.
  Reworded by Review 2.
- adr538: none
- risk: low

### GU-30  Session identity conflicts and the session user's UID
- where: `src/agent_guest/sessions.py` `SessionManager.create` (460), `free_uid` (337)
- names: `agent_guest.sessions:SessionManager.create`, `agent_guest.sessions:_identity`, `agent_guest.sessions:free_uid`, `agent_guest.sessions:UID_RANGE`
- kind: choose, admit
- decides: the lowest free UID of 20000-29999; that a repeated create with other values is `id_conflict` and one for an ended session `state_conflict`.
- inputs: the VM's user database, the session's stored identity.
- hub knows today: the outcome (state, reason).
- two devices differ: none that matters; UIDs are local to a VM.
- verdict: stays
- why: the UID and the idempotency of its own control routes are the VM's own resources.
  The reason given after a lost start was split off as RV-08 by Review 2.
- adr538: none
- risk: low

### GU-31  The A38 review-comment check runs on the device
- where: `src/agent_cli/a38_review.py` `check_comment` (2381), `select_review_comment` (1710), `second_run_status` (1624), `_covering_review_heads` (2073), `review_rules_bound` (1976), `parse_review_block` (177); `src/agent_cli/readme_only.py` `pull_is_markdown_only` (the markdown-only rule);
  reached from `src/agent_runner/github/a38.py`, `src/agent_runner/ci/github.py` `_block_ok`, `src/agent_runner/workvm/full_suite.py`, `src/agent_runner/github/text_rules.py`
- names: `agent_cli.a38_review:check_comment`, `agent_cli.a38_review:CommentCheck`, `agent_cli.a38_review:select_review_comment`, `agent_cli.a38_review:second_run_status`, `agent_cli.a38_review:_covering_review_heads`, `agent_cli.a38_review:review_rules_bound`, `agent_cli.a38_review:parse_review_block`, `agent_cli.a38_review:looks_like_review`, `agent_cli.a38_review:mixes_report_and_review`,
  `agent_cli.a38_review:RUNS`, `agent_cli.a38_review:COMPLIANCE_PROMPT`, `agent_cli.a38_review:GITHUB_COMPARE_FILES_CAP`, `agent_cli.a38_review:NOT_THE_AUTHOR`, `agent_cli.a38_review:NOT_AFTER_HEAD`
- kind: policy-check, measure-decide
- decides: whether a review comment would count for the A38 guard (author, posted after the head commit, lanes, prompt sentence, markdown-only rule, covered head) before `github.comment` posts it; and, through `parse_review_block`, which head a comment names for the holds in the runner.
- inputs: the comment text, GitHub reads with a credential (pull request, `REVIEW.md` at the base, commit times, compare), and `posted_at`, normally the device's clock.
- hub knows today: the outcome (the operation succeeds or fails with the guard's reasons).
- two devices differ: the parser is the copy in each device's checkout: two devices on different commits accept or refuse the same comment differently, and can disagree with the pinned guard action on GitHub; a wrong device clock fails "posted after the head".
- verdict: moves
- why: the central executor runs `github.comment` from P4 on, with the credential and one version of the parser; the check belongs there.
  The uses of `parse_review_block` for the Review 1 holds move with the P7 step that lets the central executor answer `review`.
- adr538: P4 (`github.comment`), P7 (the `review` answer for the holds)
- risk: medium

### GU-32  Which mailbox folder is the spam folder, and how much mail is read
- where: `src/agent_cli/account_login.py` `_junk_folder` (207), `_link_in` (166); reached from `src/agent_runner/mail/reader.py`, `src/agent_runner/login/mailcode.py`, `src/agent_runner/login/automation.py`, `src/agent_runner/login/requests.py`
- names: `agent_cli.account_login:_junk_folder`, `agent_cli.account_login:JUNK_NAMES`, `agent_cli.account_login:MAX_MESSAGES`, `agent_cli.account_login:MAX_MESSAGE_BYTES`, `agent_cli.account_login:DATE_SLACK_SECONDS`, `agent_cli.account_login:IMAP_TIMEOUT_SECONDS`, `agent_cli.account_login:Mailbox`
- kind: choose, threshold
- decides: the folder with the `\Junk` flag, else the first one named spam / junk / junk e-mail; at most 10 messages of at most 1 MiB; a message dated more than 5 s before the start is too old.
- inputs: the IMAP folder list of the mailbox; the device's clock.
- hub knows today: nothing.
- two devices differ: a sign-in mail in a spam folder is found by one version and not by another; a clock off by more than 5 s misses the mail.
- verdict: moves
- why: it runs only inside `mail.find`, `mailbox.check` and the login automation, which ADR-538 moves to the central executor; one place, one clock.
- adr538: P2 (login, `mailbox.check`), P4 (`mail.find`)
- risk: low

### GU-33  Which PostgreSQL binary and port the device's own store uses
- where: `src/agent_cli/pg.py` `_bin` (84), `extra_pg_bin_dirs` (57), `_free_port` (118), `wait_ready` (272); reached from `src/agent_runner/store/cluster.py`, `src/agent_runner/enroll/org.py`, `src/agent_runner/vm/cli.py`
- names: `agent_cli.pg:_bin`, `agent_cli.pg:extra_pg_bin_dirs`, `agent_cli.pg:HARDCODED_PG_BIN_DIRS`, `agent_cli.pg:POSTGRES_APP_VERSIONS`, `agent_cli.pg:_free_port`, `agent_cli.pg:wait_ready`
- kind: choose, local-state
- decides: the first executable found in `AGENT_PG_BIN`, the `PATH`, four fixed directories or the newest Postgres.app version; a free loopback port; 10 s wait for readiness.
- inputs: the device's file system and environment.
- hub knows today: nothing.
- two devices differ: devices run different PostgreSQL versions; only the device's own store is affected.
- verdict: stays
- why: the device's own database process on its own hardware; the own-device package already pins its PostgreSQL, a platform device should too (a runbook matter).
- adr538: none
- risk: low

### GU-34  How long a delivery waits, how often it retries, and when it refuses the prompt
- where: `src/agent_guest/delivery.py` `Delivery.deliver` (424), `Delivery._wait_ready` (526), `Delivery._refuse` (659)
- names: `agent_guest.delivery:WAIT_SECONDS`, `agent_guest.delivery:ACCEPT_SECONDS`, `agent_guest.delivery:RETRIES`, `agent_guest.delivery:Delivery._refuse`
- kind: threshold, retry-policy, admit
- decides: how long a prompt waits for a starting session (120 s) and for the agent program to accept it, how often typing is retried (3), and that the prompt is refused `delivery_failed` after that.
- inputs: the constants of the guest, the session state and the screen of the pane.
- hub knows today: the outcome (`prompt_accepted`, `prompt_refused delivery_failed`).
- two devices differ: a guest of another version waits or retries differently, so the same prompt is delivered on one VM and refused on another; the start deadline the hub sends for the session (WP-06, `start.deadline_s`) and the guest's own 120 s can disagree.
- verdict: moves
- why: a wait, a retry count and a refusal after them are policy (ADR-820 section 2), not a property of the terminal; the hub sends them with the session start (`delivery.wait_s`, `delivery.accept_s`, `delivery.retries`) as it sends the start deadline, and the guest carries them out.
  Split from GU-17 by Review 1; the terminal mechanics stay there.
- adr538: none
- risk: medium

### GU-35  Which files of the conversation the guest exports into a context archive
- where: `src/agent_guest/contexts.py` `_transcript` (397)
- names: `agent_guest.contexts:_transcript`
- kind: policy-check, choose
- decides: which files of the agent program's directory go into a checkpoint: the conversation, its companion directory and its todos, but not the agent program's file history (since develop d20d3fd, #797), and never settings, credentials or hooks.
- inputs: the conversation ID, the files below the session's program directory, the fixed rule in the code.
- hub knows today: nothing; it stores the sealed archive.
- two devices differ: guests of different versions export different parts of the conversation, so the same checkpoint holds the file history on one VM and not on another, and a restore on another device finds a different set (CT-08 drops the file history again on the runner).
- verdict: moves
- why: what a checkpoint keeps is platform policy (rule E-67 of develop says what the hub stores); with P7 the guest applies the rule the hub sends, as CT-08 says for the runner side.
  The refusal of settings, credentials and hooks protects the successor session and stays a fixed rule of the guest.
  Added after Review 1: the inventory was read at c8fe593 and develop d20d3fd brought this rule.
- adr538: P7
- risk: medium

### GU-36  How long the login automation waits for the page, the sign-in mail and the end of the login
- where: `src/agent_cli/account_login.py` `MAIL_WAIT_SECONDS` (43), `FINISH_WAIT_SECONDS` (44), `URL_WAIT_SECONDS` (45); reached from `src/agent_runner/login/automation.py`
- names: `agent_cli.account_login:MAIL_WAIT_SECONDS`, `agent_cli.account_login:FINISH_WAIT_SECONDS`, `agent_cli.account_login:URL_WAIT_SECONDS`
- kind: threshold
- decides: that a login gives up when the login program opens no page within 30 s, when no sign-in mail arrives within 600 s, or when the program does not finish within 600 s.
- inputs: the constants of the module and the device's clock.
- hub knows today: the outcome of the login request (failed, with the message).
- two devices differ: a device of another version gives up a login earlier or later, so the same mailbox signs in on one device and fails on another.
- verdict: moves
- why: these are time limits of a login, policy and not physics; with ADR-538 P2 the login runs on the central executor, and the hub sends the limits with the login request as WP-25 says for the other time limits of a login.
  Found by the guard after Review 1 extended its scan to the legacy modules the runner imports.
- adr538: P2
- risk: low

## Notes

**What was read and what was not.**

- All of `src/agent_guest` was read line by line, with one exception: the 30 one-line forwarder modules in `mcp_tools/` (`browser_*`, `workvm_*`, `list_*`, `get_context`, `get_metrics`, `get_task_messages`, `get_usage`).
  For those every code line was listed (each is one `TOOL = <forwarder>(...)`) and `workvm_exec.py` was read in full; the other description strings were not read word for word.
- `agent_cli/a38_review.py`: read in full were the entry points the runner reaches and the selection logic (lines 1-200, 1377-1805, 1957-2140, 2320-2455).
  The format validators that `check_comment` calls (`validate_visible`, `validate_declaration`, `validate_review_record` and helpers, lines 200-1376) and the gate and thread functions the runner does not call (1805-1956, 2141-2320) were surveyed by signature only.
  They are all part of the one decision GU-31.
- `agent_cli/keys.py`, `store.py`, `account_login.py`: only the parts the runner imports.
  `keys.py`: `request_text`, `response_text`.
  `store.py`: `StoreError`.
  `local_ci.py`: `parse_comment`, `BEGIN_MARK`, `END_MARK`, `LocalCiError` (the refusal built on it is in `agent_runner/github/text_rules.py`).
- No tests or commands were run; this is a reading result.

**Do `agent_doubles` and `agent_platform` run on a runner device in production?**

- No code of `src/agent_runner` imports `agent_platform`, `agent_doubles`, `agent_hub` or `agent_core` (no import statement; only mentions in docstrings and comments).
- `agent_doubles`: used by tests and the local E2E orchestrator only (`docs/platform/runbooks/local-development-and-tests.md`, `Makefile`).
  Nothing in `images/`, `src/agent_runner/install/` or the runner runbooks references it.
  It does not run in production.
- `agent_platform`: it does not run in the runner process.
  It runs inside VMs: `images/provision/install.sh` (lines 159-191) copies `agent_platform`, `agent_runner`, `agent_guest` and `agent_cli/{__init__,keys}.py` into `/opt/agent-orch/lib` of every golden, as the agent tool of a hosted orchestrator (account `agent-orch`, used only by a session that claimed one).
  So a copy of `agent_runner` code is in every golden as a library of that tool; that deserves a line in the inventory.
- On disk: a platform runner device is installed with `pip install -e ".[platform]"` from a checkout (`runner-installation.md`, section 1).
  `pyproject.toml` has one distribution with `packages.find where = ["src"]`, so every package (`agent_hub`, `agent_core`, `agent_doubles`, `agent_platform`, `agent_cli`) and every console script (`agent-platform`, `agent-hub`, `agent`) is present on the device, though not started by the runner service.
  The own-device package is narrower: `install/build.py` `PACKAGES = ("agent_runner", "agent_cli", "agent_guest")`.
- The runner imports parts of the guest (`agent_guest.profiler`, `contract_version`, `sandbox`, per `install/build.py`), so guest code also runs in the runner process.

**Items that belong together.**

- GU-01, GU-02, GU-03: one work package "the hub sends the session's tool and rights set".
  Today the same list exists in `policy.py`, `driver.py`, `sandbox/settings.py` and the `mcp_tools` registry, plus the name-based rules in `profiles.py`.
  `sandbox/settings.py` is written once at golden build, so a sent list needs either a per-session settings file or enforcement by the hook and command line alone.
- GU-10, GU-11, GU-12, GU-13: all part of the central model relay (P3).
  ADR-538 section 3 still says the gateway keeps "budget"; the P3 package should state that the budget decision and the provider-specific rules move to the relay.
- GU-15, GU-16 and the lost-start case of GU-30: one package "the guest reports facts, the hub names the reason".
  It touches `src/agent_hub/sessions/recovery.py` and `src/agent_hub/contexts/start_failures.py`, which already act on the reasons.
- GU-20 depends on the runner's checkpoint code (`agent_runner.contexts.checkpoint`) and its disk threshold; the guest holds copies of both numbers.
- GU-22 depends on the hub's pull-request links and `NO_PR_AFTER` in `src/agent_hub/sessions/rows.py`.
- GU-25 and the per-session values named in GU-07, GU-16, GU-21, GU-23 could travel in one "session parameters" block of the session start, so the guest has no table of defaults.

**Constants in the guest that copy a value owned elsewhere** (each a silent coupling between a golden and a runner or hub version):

- `gateway.CREDENTIAL_REPORT_SECONDS` 10.5 against the runner's `COOLDOWN_S` 10
- `delivery.INTERRUPT_SETTLE_SECONDS` 1.5 against the runner's pause-then-suspend
- `sessions.PRESSURE_SETTLE_SECONDS` 900 against the runner's checkpoint retry window
- `sessions.DISK_PRESSURE_FREE_FRACTION` 0.3 against `VM_DISK_FREE_MIN_MIB`
- `draftpr.FLAG_MINUTES` 10 against the hub's `NO_PR_AFTER`
- `config.MAX_TOOLS_SECONDS` 30 against the runner's 120 s for `agent_starting`
- `mcp_tools/_forward.MAX_WAIT_SECONDS` 33 and `request_operation.WAIT_SECONDS` 20 against the MCP waits of 03-api.md section 12

**Conflict to settle with ADR-538.**
Section 4a (P7) moves the runner's formal checks of operation parameters into the session's guest.
GU-06 shows the guest's check already rejects bindingly against the contracts of its golden.
If P7 makes the guest the only checker, the contract version of a golden decides which operations exist.
The plan should say how a guest learns the hub's current contract (sent, or a minimum guest stand per contract change, as `contract_version.py` already allows).

**Not items, on purpose.**

- `metrics.py`, `transcript.py`, `memory.py`, `control_routes/health.py` measure and report only.
- `state.State.assign` (a VM is bound to one workgroup once) carries out the runner's order and refuses a second, different one; it is an isolation interlock.
- `sandbox/landlock.py`, `sandbox/unit.py` (apart from GU-25), `sandbox/probe.py` and `sandbox/selftest.py` are enforcement on the VM's own kernel.
- The socket and wait timeouts in `apisock.py`, `mcp_tools/_forward` and `routing.py` are transport mechanics.
