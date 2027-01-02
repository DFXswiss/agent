# Runner logic inventory: GitHub, part B

## Modules

- `src/agent_runner/github/merge_commit.py` | GB-01
- `src/agent_runner/github/merge_lists.py` | GA-51, GB-51
- `src/agent_runner/github/merge_prep.py` | GB-02, GB-03
- `src/agent_runner/github/migration_numbers.py` | DY-01, GB-04
- `src/agent_runner/github/op_prechecks.py` | none - registry table only
- `src/agent_runner/github/operator.py` | GB-09, GB-10, GB-11
- `src/agent_runner/github/operator_audit.py` | GB-12
- `src/agent_runner/github/ops.py` | GB-13, GB-14, GB-15, GB-16
- `src/agent_runner/github/pages.py` | GB-17
- `src/agent_runner/github/people.py` | GB-18
- `src/agent_runner/github/precheck.py` | GB-19, GB-20
- `src/agent_runner/github/pull_list.py` | GB-17
- `src/agent_runner/github/pull_update.py` | none - carries out parameters
- `src/agent_runner/github/pulls.py` | GB-17, GB-23, GB-24, GB-25
- `src/agent_runner/github/push.py` | GB-17, GB-26, GB-27
- `src/agent_runner/github/quota.py` | DW-02, GB-28, GB-29, GB-30, GB-50
- `src/agent_runner/github/reach.py` | GB-31
- `src/agent_runner/github/rebase.py` | GB-32, GB-33
- `src/agent_runner/github/reconcile.py` | GB-34, GB-35
- `src/agent_runner/github/repos.py` | GB-17, GB-36
- `src/agent_runner/github/requests.py` | none - handler registry only
- `src/agent_runner/github/revoke.py` | GB-34
- `src/agent_runner/github/selection.py` | GB-35
- `src/agent_runner/github/signing.py` | none - cryptography and formatting
- `src/agent_runner/github/snapshot.py` | GB-37, GB-38, RV-06
- `src/agent_runner/github/stand_in.py` | none - the nil ID of the background reads' stand-in operation for the identity resolution (the branch keeper's until ADR-1316 P9a)
- `src/agent_runner/github/tarsafe.py` | GB-39
- `src/agent_runner/github/tasks.py` | GB-12, GB-40
- `src/agent_runner/github/text_gate.py` | GB-41, GB-43
- `src/agent_runner/github/text_rules.py` | GB-42
- `src/agent_runner/github/vendor_names.py` | GB-43
- `src/agent_runner/github/watch.py` | DW-04, GB-44, GB-45, GB-46, GB-47, GB-48, GB-49

## Items

### GB-01  Verification and limits of the merge commit
- where: `src/agent_runner/github/merge_commit.py` `plan`, `unresolved`, `_apply`, `marked` (100-215)
- names: `agent_runner.github.merge_commit:plan`, `agent_runner.github.merge_commit:unresolved`, `agent_runner.github.merge_commit:_apply`, `agent_runner.github.merge_commit:_check`, `agent_runner.github.merge_commit:marked`, `agent_runner.github.merge_commit:refuse_marked`, `agent_runner.github.merge_commit:hidden`, `agent_runner.github.merge_commit:MAX_NAMED`
- kind: policy-check, threshold
- decides: whether a `github.commit` with `merge: true` is accepted (tree matches the stored preparation and decisions, no conflict markers) and which paths count against the commit limits.
- inputs: the workspace snapshot, the device's stored preparation (`runner.merge_prep`), the session's `decisions`, the head and base trees from GitHub.
- hub knows today: the outcome only (operation result or failure code `conflicts_unresolved` / `conflict_markers`).
- two devices differ: different versions accept or refuse the same merge commit (the rule changed with HOT-43, HOT-52, HOT-62), so the same resolution passes on one device and fails on another.
- verdict: moves
- why: the central executor computes, verifies, signs and pushes the merge commit; the rule then exists once.
- adr538: P4
- risk: medium

### GB-02  Merge preparation and workspace digest kept only on the device
- where: `src/agent_runner/github/merge_prep.py` `save`, `latest`, `committed`, `pushed`, `end`, `remember`, `remembered`, `matches`, `digest` (64-191)
- names: `agent_runner.github.merge_prep:save`, `agent_runner.github.merge_prep:latest`, `agent_runner.github.merge_prep:committed`, `agent_runner.github.merge_prep:pushed`, `agent_runner.github.merge_prep:end`, `agent_runner.github.merge_prep:remember`, `agent_runner.github.merge_prep:remembered`, `agent_runner.github.merge_prep:matches`, `agent_runner.github.merge_prep:digest`,
  `agent_runner.github.merge_prep:PENDING`, `agent_runner.github.merge_prep:COMMITTED`, `agent_runner.github.merge_prep:PUSHED`
- kind: local-state, policy-check
- decides: whether a normal commit is refused (`merge_pending`), whether a merge commit has a preparation to verify against, and whether a workspace counts as dirty for `github.merge_base`.
- inputs: rows `runner.merge_prep` and `runner.workspace_state` of this device; which build artefacts are ignored (`artefacts.artefact`).
- hub knows today: nothing.
- two devices differ: a session that moves to another device has no preparation and no remembered digest there: a prepared merge cannot be committed, or the workspace protection judges differently.
- verdict: moves
- why: the state belongs to the party that prepares and commits the merge (central executor), keyed by session and repository, independent of the device.
- adr538: P4
- risk: medium

### GB-03  Retention of preparations and digests
- where: `src/agent_runner/github/merge_prep.py` `prune` (194-204)
- names: `agent_runner.github.merge_prep:prune`, `agent_runner.github.merge_prep:KEEP_DAYS`, `agent_runner.github.merge_prep:PRUNE_BATCH`
- kind: threshold, schedule
- decides: that a preparation or digest older than 7 days is deleted (in the daemon task `retention`).
- inputs: row age by the device's database clock.
- hub knows today: nothing.
- two devices differ: a merge prepared more than 7 days ago is silently gone on a device with this value; another version keeps it.
- verdict: removed
- why: goes with GB-02; the central state has its own retention.
- adr538: P4
- risk: low

### GB-04  Migration number and ID assessment
- where: `src/agent_runner/github/migration_numbers.py` `assess`, `settle`, `_numbered`, `_with_ids`, `_repairs`, `overlaps`, `describe`, `Reader.inputs` (424-686, 837-872)
- names: `agent_runner.github.migration_numbers:assess`, `agent_runner.github.migration_numbers:settle`, `agent_runner.github.migration_numbers:_numbered`, `agent_runner.github.migration_numbers:_with_ids`, `agent_runner.github.migration_numbers:_repairs`, `agent_runner.github.migration_numbers:_clean`, `agent_runner.github.migration_numbers:overlaps`,
  `agent_runner.github.migration_numbers:describe`, `agent_runner.github.migration_numbers:parse_released`, `agent_runner.github.migration_numbers:Released.trusted`, `agent_runner.github.migration_numbers:Reader.inputs`, `agent_runner.github.migration_numbers:MAX_SERIES`, `agent_runner.github.migration_numbers:MAX_FILE_PAGES`, `agent_runner.github.migration_numbers:MAX_LISTED`
- kind: policy-check, rank, choose
- decides: whether a pull request is blocked for its migrations, which number or ID each file must take (`free`), which pull request keeps a shared ID (lowest number), and whether a rename is an allowed repair.
- inputs: `.agent/migrations.json`, `.agent/migration-ids.json`, `released.txt` and directory listings of the base, the pull request's files, the other open pull requests the caller happens to pass.
- hub knows today: nothing of the assessment; GitHub carries the commit status `agent/migrations` (written by `agent_runner.ci.migrations`).
  No hub counterpart found in `src/agent_hub`.
- two devices differ: versions give different findings or a different number to take; sessions on two devices are told different numbers.
- verdict: moves
- why: one assessment per base by the central executor (it already takes the keeper's reads and the CI controller's GitHub calls), sent as result to view, keeper notice and status.
  Amended 2026-12-15 by rule E-88: the keeper's reads (P9) run on the hub, not on the central executor, and `github.pull_status` is removed (ADR-1316 P2) ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md); ADR-538 §4b point 7).
- adr538: P4
- risk: high

### GB-05  Moved-target check: detection of the excuse
- where: `src/agent_runner/github/moved_target.py` `reason`, `_excuse`, `_held`, `legitimate`, `state_of`, `conflicted`, `_github`, `check`, `_new_case` (374-411, 512-725)
- names: `agent_runner.github.moved_target:reason`, `agent_runner.github.moved_target:CAUSES`, `agent_runner.github.moved_target:HOLD`, `agent_runner.github.moved_target:STILL`, `agent_runner.github.moved_target:FINAL`, `agent_runner.github.moved_target:NEGATED`, `agent_runner.github.moved_target:DONE`, `agent_runner.github.moved_target:OUTSIDER`, `agent_runner.github.moved_target:LEGITIMATE`,
  `agent_runner.github.moved_target:legitimate`, `agent_runner.github.moved_target:ASKED`, `agent_runner.github.moved_target:REFUSED`, `agent_runner.github.moved_target:WORKING`, `agent_runner.github.moved_target:state_of`, `agent_runner.github.moved_target:conflicted`, `agent_runner.github.moved_target:lasting`, `agent_runner.github.moved_target:FINAL_REFUSALS`,
  `agent_runner.github.moved_target:_github`, `agent_runner.github.moved_target:check`, `agent_runner.github.moved_target:_new_case`
- kind: policy-check, measure-decide, fallback
- decides: whether a session's turn end is a forbidden "waiting for the target branch" case that is counted, reported and answered.
- inputs: the session's final text and drafts (plaintext on the device), the device's operation journal and child sessions, GitHub's `mergeable` / draft state of the task's pull requests, the account's quota (`client.low()` gives `unknown`, asked again next tick).
- hub knows today: the outcome as audit `runner.alert` `target_moved_idle` with the count; not the inputs.
- two devices differ: versions with other patterns catch or miss the same sentence; a session is woken on one device and left idle on another.
- verdict: removed
- why: a platform rule about session behaviour; the party that reads the turn end and GitHub centrally should judge it and order the answer.
  The device only hands over a prompt it is given.
- adr538: P4 for the GitHub reads ("the moved-target check"); the reading of the final text is session content (P7); the judgement itself is named by no package
- risk: medium
- done: ADR-1316 P9b (pull request #1970) removed the module: the guest applies the hub's text rule and names only its version, and the hub decides from its own state and answers through its notices (`agent_hub.movedtarget`, contracts/changes/ADR-1316-P9b.md).

### GB-06  Moved-target check: answer limit and per-device memory
- where: `src/agent_runner/github/moved_target.py` `MAX_ANSWERS`, `store`, `stored`, `settled`, `turn_start`, `answer_id` (98, 454-509, 626)
- names: `agent_runner.github.moved_target:MAX_ANSWERS`, `agent_runner.github.moved_target:store`, `agent_runner.github.moved_target:stored`, `agent_runner.github.moved_target:settled`, `agent_runner.github.moved_target:turn_start`, `agent_runner.github.moved_target:TURN_START`, `agent_runner.github.moved_target:answer_id`, `agent_runner.github.moved_target:Counts`,
  `agent_runner.github.moved_target:QUOTE_MAX`
- kind: threshold, local-state, retry-policy
- decides: that a session gets at most 2 answers in a row, that a turn end is judged once, and that an unfinished check is repeated every tick.
- inputs: row `runner.moved_target` of this device; counters since daemon start.
- hub knows today: the answer count inside the audit detail; nothing else.
- two devices differ: a session that moves starts at zero answers again; the metric restarts with each daemon.
- verdict: removed
- why: the count belongs to the session, not to the device; the hub keeps it with the decision of GB-05.
- adr538: none
- risk: low
- done: ADR-1316 P9b (pull request #1970) removed the module: the guest applies the hub's text rule and names only its version, and the hub decides from its own state and answers through its notices (`agent_hub.movedtarget`, contracts/changes/ADR-1316-P9b.md).

### GB-07  Moved-target check: which sessions are checked
- where: `src/agent_runner/github/moved_target.py` `CANDIDATES`, `run_once` (805-824)
- names: `agent_runner.github.moved_target:CANDIDATES`, `agent_runner.github.moved_target:run_once`
- kind: admit, local-state
- decides: that only main sessions of tasks whose pull request was opened on this device are checked (subagents and pull requests opened elsewhere never).
- inputs: this device's operation journal (the query of the branch keeper's `CANDIDATES` without the fork exclusion; the keeper left with ADR-1316 P9a).
- hub knows today: the hub knows every task's pull-request links (`src/agent_hub/contexts/watch.py` assigns them for the conflict watch) but is not asked here.
- two devices differ: a task whose pull request was opened on device A and whose session now runs on device B is never checked.
- verdict: removed
- why: the hub's link assignment (as for `pr-watch`) should name the sessions to check.
- adr538: none
- risk: medium
- done: ADR-1316 P9b (pull request #1970) removed the module: the guest applies the hub's text rule and names only its version, and the hub decides from its own state and answers through its notices (`agent_hub.movedtarget`, contracts/changes/ADR-1316-P9b.md).

### GB-08  Moved-target check: when the answer is handed over
- where: `src/agent_runner/github/moved_target.py` `_free`, `_answer`, `_register`, `_accepted` (742-802)
- names: `agent_runner.github.moved_target:_free`, `agent_runner.github.moved_target:_answer`, `agent_runner.github.moved_target:_register`, `agent_runner.github.moved_target:_accepted`, `agent_runner.github.moved_target:ANSWER`, `agent_runner.github.moved_target:CAUSE`
- kind: schedule, admit, retry-policy
- decides: when the platform answer is given to the session (not while a person's prompt waits or a credit/model pause holds it), that a suspended session is resumed for it (a VM start), and for which person the turn acts.
- inputs: session state, prompt queue, deliverer state, pause state, guest answers - all local.
- hub knows today: nothing until the prompt's turn produces events.
- two devices differ: versions differ in when a suspended VM is started for a platform prompt; cost and timing differ per device.
- verdict: removed
- why: a platform prompt and the resume it causes should be ordered by the hub (as it already starts sessions for the conflict watch); the device delivers.
- adr538: none
- risk: medium
- done: ADR-1316 P9b (pull request #1970) removed the module: the guest applies the hub's text rule and names only its version, and the hub decides from its own state and answers through its notices (`agent_hub.movedtarget`, contracts/changes/ADR-1316-P9b.md).

### GB-09  Who connects through the operator's GitHub token
- where: `src/agent_runner/github/operator.py` `approved`, `for_org` (73-92)
- names: `agent_runner.github.operator:approved`, `agent_runner.github.operator:for_org`
- kind: choose, local-state, policy-check
- decides: whether a `github.connect` stores the operator's token as the user's or organization's credential instead of running the device flow.
- inputs: device settings `AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE`, `OPERATOR_GITHUB_USERS`, `OPERATOR_GITHUB_ORG` (`config._operator_github`), device kind, the verified requester.
- hub knows today: nothing of the choice (the credential body is ciphertext); only the audit count of GB-12.
- two devices differ: the same user gets the operator's account on one platform device and the device flow on another, depending on which device answers the request.
- verdict: removed
- why: the operator's account becomes a GitHub identity record of the operator organization; the settings are refused on runner devices.
- adr538: P4 (settings refused with P6)
- risk: high

### GB-10  Use of the operator token file
- where: `src/agent_runner/github/operator.py` `_read`, `_check`, `_check_directory`, `read_token`, `token`, `check` (95-196)
- names: `agent_runner.github.operator:_read`, `agent_runner.github.operator:_check`, `agent_runner.github.operator:_check_directory`, `agent_runner.github.operator:read_token`, `agent_runner.github.operator:token`, `agent_runner.github.operator:check`, `agent_runner.github.operator:MAX_BYTES`
- kind: policy-check, local-state
- decides: whether the token file is usable (owner, mode, directory, format) and so whether the operator path works on this device at all.
- inputs: the file's and directory's ownership and mode on this host.
- hub knows today: nothing (doctor line `operator_github` is local).
- two devices differ: the operator path works on one device and silently fails on another.
- verdict: removed
- why: no token file exists after the operator's account is a record.
- adr538: P4 (file and setting gone with P6)
- risk: low

### GB-11  Foreign copy of the operator's token
- where: `src/agent_runner/github/operator.py` `foreign_copy` (171-184)
- names: `agent_runner.github.operator:foreign_copy`
- kind: policy-check, local-state
- decides: that a user's `github` credential equal to the operator's token is never used when the user is not the operator's user.
- inputs: the local token file and `OPERATOR_GITHUB_USERS`; returns False (copy is used) on a device without the setting or with an unusable file.
- hub knows today: nothing.
- two devices differ: a device with the file refuses the copy, a device without it acts with the operator's account for that user.
- verdict: removed
- why: with one operator identity record and central execution the comparison has no second place to differ; the central executor does it once if still needed.
- adr538: P4
- risk: high

### GB-12  Audit of the operator's user list
- where: `src/agent_runner/github/operator_audit.py` `audit` (38-62); `src/agent_runner/github/tasks.py` `TASKS` (43)
- names: `agent_runner.github.operator_audit:audit`, `agent_runner.github.operator_audit:user_hmac`, `agent_runner.github.tasks:TASKS`
- kind: schedule, local-state
- decides: that the configured list is compared and audited once at each daemon start, against the list this device audited last.
- inputs: `OPERATOR_GITHUB_USERS`, table `runner.operator_github_user`.
- hub knows today: the outcome (audit `runner.operator_github_users` with counts per device).
- two devices differ: each device audits its own list; the hub sees per-device counts that need not agree.
- verdict: removed
- why: the list is no device setting after GB-09.
- adr538: P4 (table deleted by the store migration of P6)
- risk: low

### GB-13  Which credential record an operation opens
- where: `src/agent_runner/github/ops.py` `data_client`, `_body`, `identity_body`, `identity_client`, `actor_client`, `client_of` (82-104, 201-257)
- names: `agent_runner.github.ops:data_client`, `agent_runner.github.ops:_body`, `agent_runner.github.ops:identity_body`, `agent_runner.github.ops:identity_client`, `agent_runner.github.ops:actor_client`, `agent_runner.github.ops:client_of`, `agent_runner.github.ops:NotConnected`
- kind: choose, policy-check, fallback
- decides: whether the operation acts with the resolved identity or the task owner's primary record, and refuses when the primary record or its owner changed since the pre-check.
- inputs: pre-check data, the device's credential cache, `acting.primary_record_id`, the hub when a record is missing.
- hub knows today: the identity IDs it sent (GB-35); not which record was opened.
- two devices differ: a device with a stale credential cache opens another record or answers `github_not_connected` where another device works.
- verdict: moves
- why: the central executor opens the record; a runner opens no credential.
- adr538: P4
- risk: high

### GB-14  Scope of a company App's token
- where: `src/agent_runner/github/ops.py` `app_client`, `on_repo`, `widened_client`, `app_installation_lists`, `quota_owner` (72-198)
- names: `agent_runner.github.ops:app_client`, `agent_runner.github.ops:jwt_client`, `agent_runner.github.ops:on_repo`, `agent_runner.github.ops:OnRepo`, `agent_runner.github.ops:widened_client`, `agent_runner.github.ops:app_installation_lists`, `agent_runner.github.ops:READ_PULLS`, `agent_runner.github.ops:READ_CONTENTS`,
  `agent_runner.github.ops:quota_owner`
- kind: choose, fallback
- decides: which repository and permissions an installation token is minted for, when it is widened, that a `401`, or a `404` of the repository the token was minted for, drops the cached token (after such a `404` GitHub is asked for the installation), and which rate gate (account, installation, App) a client counts against.
- inputs: the operation type and repository, the record's body, the device's token cache.
- hub knows today: nothing.
- two devices differ: versions mint tokens of different width for the same work (a rights difference).
- verdict: moves
- why: the central executor holds the App key and mints the tokens.
- adr538: P4
- risk: medium

### GB-15  Mapping of GitHub failures to codes and retries
- where: `src/agent_runner/github/ops.py` `failure`, `_github_failure`, `executor`, `_refused`, `not_installed` (260-315)
- names: `agent_runner.github.ops:failure`, `agent_runner.github.ops:_github_failure`, `agent_runner.github.ops:executor`, `agent_runner.github.ops:_refused`, `agent_runner.github.ops:not_installed`
- kind: retry-policy, fallback
- decides: which GitHub failure is retryable with which `retry_after`, which ends the operation, and which becomes `repo_not_accessible` with a next step.
- inputs: GitHub's status, headers and message.
- hub knows today: the outcome (failure code of the operation).
- two devices differ: the same GitHub failure is retried on one version and final on another.
- verdict: moves
- why: belongs to the executor of the GitHub call.
- adr538: P4
- risk: medium

### GB-16  Validation bounds of GitHub answers
- where: `src/agent_runner/github/ops.py` `text`, `integer`, `obj`, `flag` and the patterns (48-57, 318-343)
- names: `agent_runner.github.ops:REPO_RE`, `agent_runner.github.ops:LOGIN_RE`, `agent_runner.github.ops:MAX_NUMBER`, `agent_runner.github.ops:MAX_GITHUB_ID`, `agent_runner.github.ops:text`, `agent_runner.github.ops:integer`
- kind: policy-check
- decides: that an answer outside the result contract is `upstream_error` instead of being passed on.
- inputs: GitHub's answer.
- hub knows today: the contracts (`contracts/ops/objects.json`) are shared; the hub does not see the content.
- two devices differ: a contract change accepted by one version fails on another.
  Listed for completeness; mostly parsing.
- verdict: moves
- why: validation of what the executor returns goes with the executor.
- adr538: P4
- risk: low

### GB-17  Result cuts, list defaults and counts
- where: `src/agent_runner/github/pages.py` `fit`, `next_page` (47-64);
  `src/agent_runner/github/pulls.py` `get_pull_request`, `fit`, `_head`, `_prefix`, `readable`, `window`, `follow` (181-343);
  `src/agent_runner/github/issues.py` `get_issue`, `comment_note` (233-313); `src/agent_runner/github/pull_list.py` `list_pull_requests` (56-79);
  `src/agent_runner/github/repos.py` `list_repositories` (72-88); `src/agent_runner/github/push.py` `brought`, `list_commits` (205-247)
- names: `agent_runner.github.pages:RESULT_BUDGET`, `agent_runner.github.pages:MAX_PAGE`, `agent_runner.github.pages:MAX_COMMENT_DEPTH`, `agent_runner.github.pages:fit`,
  `agent_runner.github.pulls:RESULT_BUDGET`, `agent_runner.github.pulls:PATCH_LIMIT`, `agent_runner.github.pulls:MAX_TITLE`, `agent_runner.github.pulls:MAX_TEXT`,
  `agent_runner.github.pulls:MAX_FILES`, `agent_runner.github.pulls:MAX_COMMENTS`, `agent_runner.github.pulls:fit`, `agent_runner.github.pulls:window`, `agent_runner.github.pulls:follow`,
  `agent_runner.github.pulls:PULL_KEYS`, `agent_runner.github.pulls:OLDER_PULL_KEYS`, `agent_runner.github.pulls:_head`, `agent_runner.github.pulls:_prefix`,
  `agent_runner.github.pulls:readable`, `agent_runner.github.issues:get_issue`, `agent_runner.github.issues:COMMENTS_NOTE`, `agent_runner.github.issues:comment_note`, `agent_runner.github.issues:WIDEST_PAGE`,
  `agent_runner.github.pull_list:MAX_PULLS`, `agent_runner.github.pull_list:list_pull_requests`, `agent_runner.github.repos:MAX_REPOSITORIES`, `agent_runner.github.push:MAX_BROUGHT`, `agent_runner.github.push:MAX_PULL_COMMITS`
- kind: threshold, rank, fallback
- decides: what is dropped first when a result is too large (`github.get_pull_request` and `github.get_issue`: the body first, continued by `body_offset`, then the newest comments, the last one cut instead of left out, then files, title; patches by a 1 MiB total), the list defaults when a parameter is absent (`open`, `created`, `desc`, 30, page 1), and how many entries a result names.
- inputs: GitHub's answer; the 256 KiB event size is physics, the order of dropping and the budgets are policy (48 KiB for those two, what a session reads in one answer, 2026-12-18; 200 KiB for the listings).
- hub knows today: the contracts' maxima; not the choice of what is cut.
- two devices differ: the same pull request reads differently (other parts missing) by device version.
- verdict: moves
- why: the central executor builds the result.
- adr538: P4
- risk: low

### GB-18  Who may be named as co-author
- where: `src/agent_runner/github/people.py` `account`, `operator_account_id`, `login_of` (32-71)
- names: `agent_runner.github.people:account`, `agent_runner.github.people:operator_account_id`, `agent_runner.github.people:login_of`, `agent_runner.github.people:ATTRIBUTE`
- kind: policy-check, local-state, fallback
- decides: that a person whose identity is the operator's account is not named as co-author; a failed lookup of the operator's account ID counts as unknown and is not remembered.
- inputs: the person's credential body, the local operator token file, one `GET /user` per daemon.
- hub knows today: nothing.
- two devices differ: a commit carries a co-author trailer on a device without the operator file and none on a device with it.
- verdict: moves
- why: attribution is decided where the commit is built (central executor), with the operator identity as a record.
- adr538: P4
- risk: medium

### GB-19  Repository access pre-check and routing to the fork
- where: `src/agent_runner/github/precheck.py` `repo_access`, `connection`, `list_repositories` (45-109)
- names: `agent_runner.github.precheck:repo_access`, `agent_runner.github.precheck:connection`, `agent_runner.github.precheck:list_repositories`, `agent_runner.github.precheck:PULL_TYPE`, `agent_runner.github.reach:PUSH_TYPES`
- kind: admit, choose, retry-policy
- decides: whether an operation is admitted, held (`repo_not_accessible`, `github_not_connected`) or rejected (`upstream_error`, "a pre-check is not retried"), and whether a write goes to the repository or the identity's fork.
- inputs: `GET /repos/{repo}` with the identity's token, the operation type, the workgroup's repository list (sent by the hub).
- hub knows today: the outcome (registration, hold reason or local rejection); the hub sends the allow-list.
- two devices differ: the same operation is held on one device and rejected on another; the write lands in the fork or the repository depending on the version's routing.
- verdict: moves
- why: a check that needs a credential runs at the central executor before it executes.
- adr538: P4
- risk: medium

### GB-20  Hold or refuse a missing connection
- where: `src/agent_runner/github/precheck.py` `verified_connection` (56-76)
- names: `agent_runner.github.precheck:verified_connection`
- kind: admit, measure-decide
- decides: whether `github.request_connection` is held until the owner connects or ends at once with `identity_unavailable` (this device can never read the connection), and whether the record's account is the one GitHub names.
- inputs: `identity.waiting_helps` (the device's reader eligibility in the verified logs), `GET /user`.
- hub knows today: the outcome.
- two devices differ: the outcome depends on whether this particular device is a reader of the owner's credential key - the same task is held on one device and refused on another.
- verdict: moves
- why: with central execution no per-device reader question exists.
- adr538: P4
- risk: medium

### GB-23  Re-reading `mergeable`
- where: `src/agent_runner/github/pulls.py` `read_pull` (144-159)
- names: `agent_runner.github.pulls:read_pull`, `agent_runner.github.pulls:REREAD_DELAYS`
- kind: retry-policy, threshold
- decides: that an open pull request whose `mergeable` is null is read again after 1 s and 2 s, then null is passed on.
- since ADR-2032: `github.get_pull_request` reads once and passes a null `mergeable` on; only the conflict watch reads again.
- since ADR-2032 (#2326): a read of the title and text (`text`) is also left to REST when the answer lacks the title, the text or the changed file count (`pullbatch.textual`), or the author's kind is neither `User` nor `Bot` (`pullbatch.AUTHORS`).
- since ADR-2032 S11 (#3032): an unsettled merge state is no reason for REST; the count of changed files is then unknown, and only a text not judged before reads it (`pulls.read_counted`).
- inputs: GitHub's answer.
- hub knows today: nothing.
- two devices differ: negligible (three counted requests instead of one).
- verdict: moves
- why: part of the read the central executor makes.
- adr538: P4
- risk: low

### GB-24  Own creation or adoption of an existing pull request
- where: `src/agent_runner/github/pulls.py` `_own`, `_opened_nothing`, `_send`, `_open_pull`, `create_pull_request` (472-614); `src/agent_runner/operations/creations.py` `judge`, `settle`
- names: `agent_runner.github.pulls:_own`, `agent_runner.github.pulls:_opened_nothing`, `agent_runner.github.pulls:_send`, `agent_runner.github.pulls:_open_pull`, `agent_runner.github.pulls:create_pull_request`,
  `agent_runner.operations.creations:OWN_SKEW_S`, `agent_runner.operations.creations:SENT_SPAN_S`, `agent_runner.operations.creations:judge`, `agent_runner.operations.creations:settle`, `agent_runner.operations.creations:keep_one`, `agent_runner.github.pulls:EXISTS_TEXT`
- kind: measure-decide, threshold, local-state, fallback
- decides: whether an open pull request for the same head and base is the session's own creation or `existing` (adopted), and that a `422` "already exists" is answered with the existing one.
- inputs: GitHub's `created_at` and author, the device's clock (plus or minus 30 s), every `POST` this device sent for the same head with how it ended (`runner.creation_post`), the session's own only for the same base.
- hub knows today: the outcome (`existing` in the result; the link is sealed as adopted).
- two devices differ: a device with a skewed clock, or one that does not hold the earlier failed operation (session moved), turns the task's own pull request into an adopted one; CI counts only a result without `existing`, and the task shows "no PR".
- verdict: moves
- why: the central executor sends the `POST` and knows whether it sent it; no clock comparison between a device and GitHub is needed.
- adr538: P4
- risk: medium

### GB-25  `brief` without checks
- where: `src/agent_runner/github/pulls.py` `_brief` (459-482)
- names: `agent_runner.github.pulls:_brief`
- kind: fallback
- decides: that a lasting refusal of the checks reads returns the answer without `checks`, while rate limits, `401` and SSO fail the read.
- inputs: GitHub's failure kind.
- hub knows today: the outcome.
- two devices differ: negligible.
- verdict: moves
- why: part of the executor.
- adr538: P4
- risk: low

### GB-26  Widening an App token by `workflows: write`
- where: `src/agent_runner/github/push.py` `check`, `_workflows`, `workflows_between`, `_beyond_default`, `_workflow_files`, `app_widens`, `app_widens_new_ref`, `execute` (61-179, 355-361)
- names: `agent_runner.github.push:workflows_between`, `agent_runner.github.push:_workflows`, `agent_runner.github.push:app_widens`, `agent_runner.github.push:app_widens_new_ref`, `agent_runner.github.push:execute`, `agent_runner.github.push:MAX_COMPARE_FILES`, `agent_runner.github.push:_beyond_default`, `agent_runner.github.push:_workflow_files`, `agent_runner.github.push:MAX_DIRECTORY_FILES`
- kind: choose, fallback, threshold
- decides: whether a ref move by a company App asks for `workflows: write` (a changed workflow, or one that differs from the default branch's); no base, an unanswerable compare or 300 listed files count as "yes".
- inputs: GitHub's compare of base and target, and its lists of `.github/workflows` at the target and at the default branch.
- hub knows today: nothing.
- two devices differ: versions grant a wider token for the same push (rights difference), or a push fails for a missing permission on one version.
- verdict: moves
- why: the token's holder (central executor) decides its scope.
- adr538: P4
- risk: medium

### GB-27  Fast-forward rule and settlement of a push
- where: `src/agent_runner/github/push.py` `push`, `_fast_forward`, `_settled`, `head`, `_commit`, `verification` (118-234)
- names: `agent_runner.github.push:push`, `agent_runner.github.push:_fast_forward`, `agent_runner.github.push:_settled`, `agent_runner.github.push:_commit`, `agent_runner.github.push:verification`
- kind: policy-check, fallback
- decides: that a branch moves only fast-forward (never forced), that a refused write counts as success when the branch is at the commit, and that an unreadable commit is reported `unknown` instead of failing; it also marks the local preparation `pushed` and records the push for checkpoints.
  Since 2026-12-26 (#3055) the commit graph tells the fast-forward (`gitdata.contains`), and the branch moves with a Git push from exactly the commit seen (`gitsend.move`), else over REST.
- inputs: GitHub's ref and compare, `runner.merge_prep`, `gittree.record_push`, the task's own commits (`results.own_commits`, which asks the hub's registry).
- hub knows today: the outcome; the hub registers the task's commits.
- two devices differ: low for the rule; the local `pushed` mark (GB-02) exists only on the pushing device.
- verdict: moves
- why: the central executor pushes.
- adr538: P4
- risk: medium

### GB-28  Budget scheduler of a GitHub account's quota
- where: `src/agent_runner/github/quota.py` `Budget.hold`, `Budget.low`, `Budget.fair`, `Budget.behind`, `Budget.spend`, `lane_of` (160-168, 202-276)
- names: `agent_runner.github.quota:Budget.hold`, `agent_runner.github.quota:Budget.low`, `agent_runner.github.quota:Budget.fair`, `agent_runner.github.quota:Budget.behind`, `agent_runner.github.quota:Budget.spend`, `agent_runner.github.quota:Budget.share`, `agent_runner.github.quota:lane_of`, `agent_runner.github.quota:RESERVE_SHARE`, `agent_runner.github.quota:FLOOR_READ`,
  `agent_runner.github.quota:FAIR_FROM`, `agent_runner.github.quota:WINDOW_S`, `agent_runner.github.quota:BACKGROUND_KINDS`, `agent_runner.github.quota:WRITES`, `agent_runner.github.quota:CALLER`
- kind: admit, schedule, rank, measure-decide, threshold, local-state
- decides: which request goes now and which waits: writes always, background work not below 30 %, reads not below 5 %, and below 50 % a session over its even share waits.
- inputs: GitHub's rate headers as this daemon last saw them, the requests this daemon's sessions spent in the window, the device's clock.
- hub knows today: nothing (the figures go only to the device's monitoring textfile).
- two devices differ: each device has its own budget view and its own fair split of the same account: `remaining` is stale wherever the other device spent, the "even share" counts only local sessions, and both devices spend the reserve; this is the failure of 2026-12-01 again as soon as one account works on two devices.
- verdict: moves
- why: one scheduler where every request of the account passes (the central executor makes every GitHub call).
- adr538: P4
- risk: high

### GB-29  Fresh answers without asking GitHub
- where: `src/agent_runner/github/quota.py` `fresh_for`, `keeps`, `ResponseCache.fresh`, `ResponseCache.written` (178-199, 404-417)
- names: `agent_runner.github.quota:fresh_for`, `agent_runner.github.quota:keeps`, `agent_runner.github.quota:ResponseCache.fresh`, `agent_runner.github.quota:ResponseCache.written`, `agent_runner.github.quota:FRESH_REPO_S`, `agent_runner.github.quota:FRESH_CHECKS_S`, `agent_runner.github.quota:UNFRESH_KINDS`
- kind: threshold, local-state, measure-decide
- decides: that the repository's answer is reused for 300 s and check runs for 60 s unless this daemon wrote to the repository; a merge's gates (`github.merge`, an auto-merge attempt) always ask.
  Since 2026-12-23 (#2272) a write of content (`quota.CONTENT_WRITES`) by this daemon does not end the reuse of the repository's answer.
  Since 2026-12-23 (#2272) the answer of an empty repository (`size` no int above 0) is never reused, for an App's answer too.
- inputs: the daemon's cache and write generations, the device's clock.
- hub knows today: nothing.
- two devices differ: a write from another device does not end the freshness here: a pre-check sees the repository and a session sees checks up to 300 s / 60 s old.
- verdict: moves
- why: with one executor every write invalidates the one cache.
- adr538: P4
- risk: medium

### GB-30  How long a step waits for the quota
- where: `src/agent_runner/github/quota.py` `Note`, `noted`, `unavailable`, `wrote`, `DEFAULT_WAIT_S` (85-87, 279-317)
- names: `agent_runner.github.quota:Note`, `agent_runner.github.quota:NOTE`, `agent_runner.github.quota:noted`, `agent_runner.github.quota:unavailable`, `agent_runner.github.quota:wrote`, `agent_runner.github.quota:DEFAULT_WAIT_S`
- kind: retry-policy, threshold
- decides: the seconds the pipeline holds an operation (60 s when GitHub names none), that a transient failure holds a pre-check instead of rejecting it, and that a step that began writing is never held.
- inputs: GitHub's reset and `Retry-After`, the step's own requests.
- hub knows today: the hold reason `github_quota` of the operation (set by `src/agent_runner/operations/pipeline.py`).
- two devices differ: operations of the same account resume at different times per device.
- verdict: moves
- why: goes with the scheduler of GB-28.
- adr538: P4
- risk: medium

### GB-50  How long a hold below the daemon's own budget floors lasts
- where: `src/agent_runner/github/quota.py` `OWN_FLOOR_RECHECK_S` (126), `Budget.recheck` (528), `Budget.hold` (546); line numbers of `develop` a6bc5da
- names: `agent_runner.github.quota:OWN_FLOOR_RECHECK_S` (listed in `tests/platform/runner_decisions/WP-30.json`, `ceiling` 18)
- kind: threshold, schedule, fallback
- decides: How long a request held below the daemon's own floors of GB-28 waits before the scheduler judges it again: at most 60 s instead of until the reset, because the daemon's own floors hold only while no view of the hub does (its start before the first answer, a hub out of reach, a budget the hub has no view of yet) and the next report may bring a view with lower floors (`Budget.recheck`).
- inputs: the hub's view of the account's budget (`Budget.shared`: its `until`, `reset` and `following`), the device's clock.
- hub knows today: its own validity of a view, `agent_hub.github_budgets.view.VALID_FOR_S`, which the device's constant copies; it decides the floors anew every `NEXT_S` (ADR-1051 section 2).
- two devices differ: Only when the constants of the hub and the device differ between releases: a device judges a held request again earlier or later than the hub's next view would allow.
- verdict: moves
- why: a policy threshold and a schedule of a fallback, not a physical necessity (ADR-820 section 3, `REVIEW.md` "A device decides nothing (E-76)"): it goes with the scheduler of GB-28, and once the central executor holds the one budget of an account no device holds a request below a floor of its own.
  Added after #2108, which brought the name; the inventory had missed it.
- adr538: P4
- risk: low

### GB-51  Which maximum and which header of a generated list a merge keeps
- where: `src/agent_runner/github/merge_lists.py` `_fixed` (219), `merge` (268); line numbers of `develop` a70c4708
- names: `agent_runner.github.merge_lists:_fixed`, `agent_runner.github.merge_lists:merge` (listed in `tests/platform/runner_decisions/WP-27.json`, `ceiling` 12)
- kind: choose
- decides: that the lower maximum (`max_ms`) with its reason stays when both sides changed the one of an endpoint, and that the merged list is written with the longer of the two headers.
- inputs: the two versions of the list and their common ancestor.
- hub knows today: nothing.
- two devices differ: with different runner versions the same merge keeps another maximum, or stays a conflict on one of them.
- verdict: moves
- why: it is a rule about the content of a list, not a physical necessity (ADR-820 section 3): it goes with the merge rules of GA-51 to the central executor.
  Added after the columns `max_ms` and `max_reason` of ADR-3037's lists, which brought the names; the inventory had missed them.
- adr538: P4
- risk: low

### GB-31  The one next step of an access refusal
- where: `src/agent_runner/github/reach.py` `next_step`, `_missing`, `_token_step`, `_approval_url`, `check_write`, `_installed`, `fine_grained_url`, `classic_url` (104-216)
- names: `agent_runner.github.reach:next_step`, `agent_runner.github.reach:_missing`, `agent_runner.github.reach:_token_step`, `agent_runner.github.reach:_approval_url`, `agent_runner.github.reach:install_step`, `agent_runner.github.reach:check_write`, `agent_runner.github.reach:_installed`, `agent_runner.github.reach:refusal`, `agent_runner.github.reach:FINE_GRAINED_PERMISSIONS`,
  `agent_runner.github.reach:CLASSIC_SCOPES`, `agent_runner.github.reach:TOKEN_DAYS`, `agent_runner.github.reach:PUSH_TYPES`, `agent_runner.github.reach:MESSAGES`
- kind: choose, local-state, admit
- decides: which step the person is told (connect, install the App, approve the OAuth App, authorise SSO, new token, check access), with which pre-filled permissions and lifetime, and whether a write is refused because no installation covers the repository.
- inputs: GitHub's refusal, the token's kind, the device settings `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_APP_SLUG`, `GITHUB_WEB_URL`.
- hub knows today: the outcome (hold `github_access` with `next_step`, shown in the task's chat).
- two devices differ: devices with different settings tell the same person different steps for the same refusal.
- verdict: moves
- why: the settings become the central executor's; one answer per refusal.
- adr538: P4 (settings refused with P6)
- risk: medium

### GB-32  Admission rules of `github.rebase`
- where: `src/agent_runner/github/rebase.py` `check`, `_upstream_tip` (99-154)
- names: `agent_runner.github.rebase:check`, `agent_runner.github.rebase:_upstream_tip`
- kind: admit, policy-check, fallback, measure-decide
- decides: that only a fork's branch whose head this task created is rebased, onto the fork's parent when it is on the workgroup's list, under the lease; fixes the upstream tip and the committer time (`github.wall()`, the device's clock) for every attempt; an App not installed on the upstream falls back to the operation's own client.
- inputs: GitHub's repository and refs, the task's own commits (hub registry), workgroup settings, the device's clock.
- hub knows today: the outcome; it registers the task's commits.
- two devices differ: a device clock that is off writes commits with a wrong committer time; versions differ in what is refused.
- verdict: moves
- why: the central executor rebases and signs.
- adr538: P4
- risk: medium

### GB-33  Replay limits and repeat of a rebase
- where: `src/agent_runner/github/rebase.py` `_line`, `_Reads.blob`, `_merged`, `written_before`, `_replay`, `_move`, `rebase` (162-416)
- names: `agent_runner.github.rebase:MAX_COMMITS`, `agent_runner.github.rebase:MAX_BLOB_READS`, `agent_runner.github.rebase:MAX_PATHS_NAMED`, `agent_runner.github.rebase:_line`, `agent_runner.github.rebase:_merged`, `agent_runner.github.rebase:written_before`, `agent_runner.github.rebase:_replay`, `agent_runner.github.rebase:_move`, `agent_runner.github.rebase:rebase`
- kind: threshold, policy-check, fallback
- decides: at most 100 commits and 1000 blob reads, only a linear line, any conflict stops with nothing moved, an already-applied commit is dropped, an earlier attempt's commits are reused, and the forced move is settled like a push.
- inputs: GitHub's compare, trees and blobs.
- hub knows today: the outcome.
- two devices differ: a branch one version rebases is `merge_unsupported` or `size_exceeded` on another.
- verdict: moves
- why: part of the central rebase.
- adr538: P4
- risk: low

### GB-34  Revoking a disconnected token at GitHub
- where: `src/agent_runner/github/revoke.py` `remember`, `_skipped`, `revoke`, `subscribe` (56-116); `src/agent_runner/github/reconcile.py` `step` (20-21, 31)
- names: `agent_runner.github.revoke:remember`, `agent_runner.github.revoke:_forget`, `agent_runner.github.revoke:_skipped`, `agent_runner.github.revoke:revoke`, `agent_runner.github.revoke:subscribe`, `agent_runner.github.reconcile:step`
- kind: elect, policy-check, local-state, retry-policy
- decides: whether a token is revoked at GitHub when its record is deleted: only by the device that minted it, only while that device is an eligible reader, never the operator's token or an App; a failed revocation is not retried (the hash is forgotten first).
- inputs: table `runner.github_minted` of this device, the device's eligibility, the local operator token file, the purge event of the credential cache.
- hub knows today: nothing (it deletes the record; the outcome is only a local log line).
- two devices differ: only the minting device can revoke; if it is offline, replaced, not eligible any more or GitHub fails once, the token stays valid at GitHub after the user disconnected GitHub and nobody knows.
- verdict: moves
- why: the central executor revokes on the hub's delete and reports the outcome; ADR-538 hands the `github_minted` hashes over.
- adr538: P4
- risk: high

### GB-35  Stored identity choices and their gaps
- where: `src/agent_runner/github/selection.py` `store`, `enabled`, `choices`, `_task_choice`, `_child_choice`, `defaults` (97-197); `src/agent_runner/github/reconcile.py` `selection_step` (24-28, 31)
- names: `agent_runner.github.selection:store`, `agent_runner.github.selection:enabled`, `agent_runner.github.selection:choices`, `agent_runner.github.selection:_task_choice`, `agent_runner.github.selection:_child_choice`, `agent_runner.github.selection:defaults`, `agent_runner.github.selection:parse_enablement`, `agent_runner.github.reconcile:selection_step`
- kind: local-state, fallback, choose
- decides: which identity a session acts with when the hub's last answer does not say: the stored answer stays without a desired state; an unlisted main session takes the task's identity from another session; an unlisted subagent takes the identity of its `subagent.request` or its parent's, else waits;
  a company record counts as enabled for every workgroup while the hub never sent the enablement list.
- inputs: the hub's desired state (`sessions[].github_identity`, `task_github_identity`, `github_defaults`, `github_enablement`), the device's operation journal.
- hub knows today: the hub decides the choices, defaults and enablement (`src/agent_hub/github/identities.py`, `src/agent_hub/github/device_state.py`, `src/agent_hub/device/state.py`); the device fills the gaps and makes the final pick in `identity.resolve` (group A).
- two devices differ: a device with an older stored answer acts with another GitHub account than a device that reached the hub; the "enabled while unknown" default lets a company account act in a workgroup it was not enabled for.
- verdict: moves
- why: the hub sends the one resolved identity with each operation (or the central executor resolves it against the hub's current state); no stored copy, no gap rule.
- adr538: P4 (by consequence: the executor that opens the record resolves it); not named explicitly
- risk: high

### GB-36  Listing repositories: fallback list
- where: `src/agent_runner/github/repos.py` `_lists`, `list_repositories` (51-88)
- names: `agent_runner.github.repos:_lists`, `agent_runner.github.repos:list_repositories`, `agent_runner.github.repos:APP_REFUSALS`
- kind: fallback
- decides: that a token GitHub refuses at the App endpoints lists `/user/repos` instead, and that data without `restricted` counts as restricted when its list is not empty.
- inputs: GitHub's refusal kind, the pre-check data.
- hub knows today: the outcome.
- two devices differ: negligible.
- verdict: moves
- why: part of the executor.
- adr538: P4
- risk: low

### GB-37  Limits and checks of the workspace export
- where: `src/agent_runner/github/snapshot.py` `take`, `read_export`, `_manifest`, `_file`, `trim`, `guest_code` (180-330)
- names: `agent_runner.github.snapshot:take`, `agent_runner.github.snapshot:read_export`, `agent_runner.github.snapshot:_manifest`, `agent_runner.github.snapshot:MAX_EXPORT_BYTES`, `agent_runner.github.snapshot:MAX_FILE_BYTES`, `agent_runner.github.snapshot:MAX_FILES`, `agent_runner.github.snapshot:MAX_MANIFEST_BYTES`, `agent_runner.github.snapshot:SKIP_REASONS`,
  `agent_runner.github.snapshot:guest_code`, `agent_runner.github.snapshot:GUEST_CODES`
- kind: policy-check, threshold, retry-policy
- decides: how large a commit's export may be (1 GiB stream, 512 MiB per file, 100 000 files), that it must match its manifest exactly, and which guest failure is retryable.
- inputs: the guest's export stream and manifest.
- hub knows today: the outcome.
- two devices differ: a workspace one version commits is `size_exceeded` or invalid on another.
- verdict: moves
- why: from P4 the guest seals the snapshot to the central executor, which verifies it against the manifest; the runner carries ciphertext and cannot check it.
  Only a byte bound of the carried stream stays on the device (transport).
- adr538: P4
- risk: medium

### GB-38  Scratch directories of operations
- where: `src/agent_runner/github/snapshot.py` `fresh`, `remove` (85-102)
- names: `agent_runner.github.snapshot:fresh`, `agent_runner.github.snapshot:remove`
- kind: local-state
- decides: that an operation works in an empty scratch directory of its own and removes it when it ends.
- inputs: file times on the device's disk.
- hub knows today: nothing.
- two devices differ: none beyond the device's own disk; the 2 h are tied to the pipeline's waiting times (10 min, 30 min), so a longer hold decided elsewhere must not exceed it.
- verdict: stays
- why: creating and removing the scratch of an operation it executes is mechanics of the device's own disk.
  The age-based sweep was split off as RV-06 by Review 2.
- adr538: none (the scratch of the GitHub executors leaves with P4)
- risk: low

### GB-39  Names a session never sees and file modes of a checkout
- where: `src/agent_runner/github/tarsafe.py` `protected`, `repack`, `_info` (100-102, 201-254)
- names: `agent_runner.github.tarsafe:PROTECTED_SEGMENTS`, `agent_runner.github.tarsafe:protected`, `agent_runner.github.tarsafe:repack`, `agent_runner.github.tarsafe:FILE_MODE`, `agent_runner.github.tarsafe:EXEC_MODE`, `agent_runner.github.tarsafe:DIR_MODE`, `agent_runner.github.tarsafe:MAX_HEADER`
- kind: policy-check
- decides: which repository files are withheld from a session's workspace (the agent's instruction and configuration file names of `PROTECTED_SEGMENTS`, and `.gitconfig`) and kept unchanged by commits; links are skipped; modes are reduced to 0600/0700.
- inputs: the archive's member names.
- hub knows today: nothing.
- two devices differ: a device with an older list hands a session an instruction file another device withholds (prompt injection through the repository), and the digest of GB-02 and the merge plan of GB-01 treat the path differently.
- verdict: moves
- why: the central executor repacks the archive before it seals it to the guest; the list exists once.
  The path, link, sparse and header checks stay with whoever reads an untrusted archive (safety interlock).
- adr538: P4
- risk: high

### GB-40  The conflict watch's tick (the branch keeper's until ADR-1316 P9a)
- where: `src/agent_runner/github/tasks.py` `run_watch`, `_watch` (24-42)
- names: `agent_runner.github.tasks:run_watch`, `agent_runner.github.tasks:_watch`, `agent_runner.github.tasks:TASKS`, `agent_runner.github.events:TICK_S`
- kind: schedule
- decides: that every 120 s after the previous tick ended, each enrolled device runs the conflict watch for its own sessions (the branch keeper's round was removed by ADR-1316 P9a, the moved-target check after the watch by P9b); a failing part is logged and the loop goes on.
- inputs: the device's clock and whether it is enrolled.
- hub knows today: nothing of the timing; it answers `GET /v1/device/pr-watch` when asked (`src/agent_hub/contexts/watch.py`).
- two devices differ: every device polls on its own rhythm; a daemon restart or a slow round delays all its sessions; no election, so the load at GitHub grows with the number of devices.
- verdict: moves
- why: the hub (or the central executor's periodic task) decides when a pull request is read and orders the device only to hand a notice; the device does nothing by a timer of its own.
- adr538: none - ADR-538 sections 2 and 6 keep "the timing of the round" on the runner explicitly; this is the gap to the owner's rule
- risk: medium

### GB-41  Comment gate: which rule binds a text
- where: `src/agent_runner/github/text_gate.py` `checked`, `judge`, `binding_rule`, `base_ref`, `contributing` (85-173)
- names: `agent_runner.github.text_gate:checked`, `agent_runner.github.text_gate:judge`, `agent_runner.github.text_gate:binding_rule`, `agent_runner.github.text_gate:base_ref`, `agent_runner.github.text_gate:contributing`, `agent_runner.github.text_gate:CONTRIBUTING`, `agent_runner.github.text_gate:GATED`
- kind: policy-check, choose, fallback, admit
- decides: whether a comment or pull request text is refused (`params_invalid`), and which rule judges it: the repository's `Visible summary:` line at the base branch (three paths in order), else the team rule; an unreadable rule is `upstream_error`; a pull request title is judged by `text_rules.pull_shape` like its text (no A38 marker, no review record's title, no review result; KONZEPT E-80).
- inputs: the operation's text, the repository's `CONTRIBUTING.md` read with the identity's token.
- hub knows today: the outcome (the local rejection is registered in the task's operations and audit).
- two devices differ: the same text is posted from one device and refused on another.
- verdict: moves
- why: the central executor reads the repository's rule and judges the text before it writes; one version of the gate.
- adr538: P4 (it needs a credential); the pure text check of sealed parameters is named for P7
- risk: medium

### GB-42  The comment rules themselves
- where: `src/agent_runner/github/text_rules.py` `summary`, `sections`, `shape`, `pull_shape`, `repo_rule`, `kind`, `visible`, `sentences`, `reports_review`, `titled` (229-722)
- names: `agent_runner.github.text_rules:summary`, `agent_runner.github.text_rules:sections`, `agent_runner.github.text_rules:shape`, `agent_runner.github.text_rules:pull_shape`, `agent_runner.github.text_rules:repo_rule`, `agent_runner.github.text_rules:kind`, `agent_runner.github.text_rules:exempt`, `agent_runner.github.text_rules:visible`, `agent_runner.github.text_rules:sentences`,
  `agent_runner.github.text_rules:reports_review`, `agent_runner.github.text_rules:TEAM`, `agent_runner.github.text_rules:REPORT_RULE`, `agent_runner.github.text_rules:SECTION_LIMIT`, `agent_runner.github.text_rules:LABEL_LIMIT`, `agent_runner.github.text_rules:CODES`, `agent_runner.github.text_rules:MESSAGE_LIMIT`
- kind: policy-check, threshold
- decides: what counts as visible, as a sentence, as an allowed section, as a review comment, a review record's title (KONZEPT E-80) or a local CI report, and the limits (one English sentence, six lines per section, label up to 60 characters).
- inputs: the text only.
- hub knows today: nothing of the rule's content; no counterpart found in `src/agent_hub`.
- two devices differ: as GB-41; the rule changed with ADR-382 and ADR-702, so mixed versions judge differently.
- verdict: moves
- why: one implementation at the party that writes to GitHub.
- adr538: P4 (with GB-41)
- risk: medium

### GB-43  No vendor or model names on GitHub
- where: `src/agent_runner/github/vendor_names.py` `findings`, `normalised`, `first_refusal`, `outgoing` (177-351); `src/agent_runner/github/text_gate.py` `vendor_free`, `issue_checked`, `TEXT_FIELDS` (50-82)
- names: `agent_runner.github.vendor_names:findings`, `agent_runner.github.vendor_names:normalised`, `agent_runner.github.vendor_names:first_refusal`, `agent_runner.github.vendor_names:outgoing`, `agent_runner.github.vendor_names:PREFIX_TERMS`, `agent_runner.github.vendor_names:WORD_TERMS`, `agent_runner.github.vendor_names:TERMS`, `agent_runner.github.vendor_names:AI_DOMAINS`,
  `agent_runner.github.vendor_names:OUTGOING`, `agent_runner.github.vendor_names:FREE_TEXT_IDS`, `agent_runner.github.text_gate:vendor_free`, `agent_runner.github.text_gate:issue_checked`, `agent_runner.github.text_gate:TEXT_FIELDS`
- kind: policy-check
- decides: which words, footers and trailers make a text refused, in which parameters and in which outgoing GitHub requests.
- inputs: the text and the request path.
- hub knows today: the outcome of a refused operation; no counterpart found in `src/agent_hub`.
- two devices differ: a device with an older term list or request table writes a name to GitHub that the owner's permanent rule forbids; what is published cannot be taken back.
- verdict: moves
- why: the backstop belongs into the one client that writes to GitHub (central executor), the pre-check next to it.
- adr538: P4
- risk: high

### GB-44  Pull requests the device watches without a link
- where: `src/agent_runner/github/watch.py` `LOCAL`, `LOCAL_MAX`, `local_links`, `assignment`, `run_once` (577-668, 1804-1849)
- names: `agent_runner.github.watch:local_links`, `agent_runner.github.watch:LOCAL`, `agent_runner.github.watch:LOCAL_MAX`, `agent_runner.github.watch:assignment`, `agent_runner.github.watch:run_once`, `agent_runner.github.watch:Memory`
- kind: choose, local-state, threshold, fallback
- decides: that besides the hub's assignment the device watches up to 200 pull requests its own journal shows a task brought its base into with `github.merge_base`, never reported to the hub (a local link has no row there, `_one`);
  that without an answer of the hub no link is watched this tick (`assignment` answers None).
  Since ADR-1316 P9a (#1965) no link is a keeper candidate any more: the keeper and its merge into the branch are gone.
- inputs: this device's `runner.operation` rows, its newest workgroup key epoch, the hub's assignment.
- hub knows today: the assigned links and their state (`src/agent_hub/contexts/watch.py`); nothing of the local ones.
- two devices differ: a continued pull request is watched only while the task's session is on the device that ran `github.merge_base`; after a move nobody watches it.
- verdict: moves
- why: the hub should know that a task works on a pull request (a link made by `github.merge_base`) and assign it like any other.
- adr538: P4 for the reads; the selection itself none
- risk: medium

### GB-45  State of a pull request and confirmation of a conflict
- where: `src/agent_runner/github/watch.py` `_mergeable`, `_unconfirmed`, `_confirmed`, `_ended`, `_link_round`, `_github_round` (889-933, 1565-1569, 1682-1765)
- names: `agent_runner.github.watch:_mergeable`, `agent_runner.github.watch:_unconfirmed`, `agent_runner.github.watch:UNCONFIRMED_ATTRIBUTE`, `agent_runner.github.watch:_confirmed`, `agent_runner.github.watch:_ended`, `agent_runner.github.watch:_link_round`, `agent_runner.github.watch:_github_round`
- kind: measure-decide, local-state, fallback, admit
- decides: the state reported for a link read at GitHub (`conflict`, `clean`, `checking`, `merged`, `closed`);
  that GitHub's `mergeable` false is a conflict only once GitHub reported it in two rounds on the same base tip and head, or in three on one head while the base moves, with no merge of the device (`_confirmed`, watch.py:916; only a clean read and another head forget the reports before), and null is `checking`;
  that a low quota skips the link; that a link the hub's reader covers is not read here (P3).
  The keeper's own three-way merge (`_paths`, files of the conflict, the "too large to compute" case) is gone with ADR-1316 P9a (#1965).
- inputs: GitHub's `mergeable`, an in-memory map of this daemon (`_unconfirmed`), the account's quota view (GB-28).
- hub knows today: the outcome (state and conflict key per link).
- two devices differ: the in-memory confirmation is lost at a restart or a move, so a conflict is told a round later or reported `checking` longer.
- verdict: moves
- why: the central executor reads the pull request and computes the conflict; the hub keeps the state.
- adr538: P4
- risk: medium
- done: ADR-1316 P3 (2026-12-21, #1968) for a link the hub's reader covers (`watch._covered`, `_reads_github`, `_hub_round`):
  the hub derives the state from its reader's row (`agent_hub.contexts.watch._derived`, served as `pull.state` only for a pull request `hub.core_pull_task` ties to the link's task) and decides when the title and text are judged again (`text_due`);
  the device reports the state as it is, with no read (the keeper's merge, which confirmed it before, is gone with ADR-1316 P9a); a link the reader does not cover still decides here.
  Since the follow-up of #1968 a covered link whose named pull request the hub's records do not tie to its task (formerly `unbound`) is read nowhere either; the hub names `untied` past the bound.

### GB-46  Whether a conflict is new
- where: `src/agent_runner/github/watch.py` `ROW_LOCK`, `ROW_WHERE`, `_clean`, `_conflict_row`, `claim_order`, `_clean_since` (957-1079, 1553-1562)
- names: `agent_runner.github.watch:_conflict_row`, `agent_runner.github.watch:_clean`, `agent_runner.github.watch:_clean_since`, `agent_runner.github.watch:claim_order`, `agent_runner.github.watch:ROW_LOCK`, `agent_runner.github.watch:ROW_WHERE`
- kind: policy-check, local-state, measure-decide
- decides: whether a conflict is told (again), by the rule of ADR-608 section 7 the hub applies as well: a conflict is the pull request on one head until a clean read, whatever the base tip (`_conflict_row`);
  a new head is a new conflict once the agent took the prompt of the head before or the hub kept that head as told (`_untaken`), and before that only the row's head moves;
  a clean read ends the rows of the pull request (`stale`) from before its round, so a conflict that comes back gets a new notice ID;
  a session in a turn that took the conflict of an earlier head is not asked again before its turn ends.
  The keeper's decisions (`_held`: a keeper notice not handed yet goes first, a merge in progress is left alone) are gone with ADR-1316 P9a (#1965).
- inputs: rows `runner.branch_keeper` (since P9a only the watch's conflict rows) and `runner.platform_prompt` of this device, `Memory.clean_at`, the hub's kept state and `checked_at` (the hub's clock compared with the device's row times).
- hub knows today: `told_key`, state and time per link; not the device's rows.
- two devices differ: after a move the new device has no rows and tells a known conflict again, or - with clocks apart - takes a row for older than the clean read.
- verdict: moves
- why: the hub already keeps state and told key per link; it should hold the whole "told for which conflict" record and decide.
- adr538: none (state logic; the reads are P4)
- risk: medium

### GB-47  Who tells a conflict, when, and again
- where: `src/agent_runner/github/watch.py` `_waits`, `_ready`, `_hand`, `_accepted`, `REHAND_S`, `_lost`, `_deliver`, `_hand_row`, `relayed` (811-887, 1158-1204, 1256-1355, 2021-2055)
- names: `agent_runner.github.watch:_deliver`, `agent_runner.github.watch:_hand_row`, `agent_runner.github.watch:_hand`, `agent_runner.github.watch:_ready`, `agent_runner.github.watch:_waits`, `agent_runner.github.watch:_lost`,
  `agent_runner.github.watch:relayed`, `agent_runner.github.watch:HELD`, `agent_runner.github.watch:ACTIVE`, `agent_runner.github.watch:REHAND_S`, `agent_runner.github.watch:_accepted`, `agent_runner.github.watch:remind`, `agent_runner.github.watch:_remind`, `agent_runner.github.watch:PULLS`, `agent_runner.github.watch:_formerly_told`
- kind: schedule, admit, threshold, retry-policy, choose
- decides: that the watch hands the notice itself in every live state (the keeper that handed it before is gone with ADR-1316 P9a, #1965),
  that a suspended session is resumed for it (a VM start), that a person's prompt goes first, that a pause holds it, that a working session gets it held by the guest, that a notice untaken for 600 s is handed again, and that an ended session's notice goes sealed to the hub.
  When, how often and with which text a conflict that stands still is told again the hub decides (`remind` and `remind_text` of the assignment, ADR-608 section 7); the device hands that prompt (`remind`), one at a time per session, and reports it once the agent took it, until the hub answered (`runner.branch_keeper.reminder_prompt_id`).
  What stays on the device of it is one thing: it puts the names of the pull requests at the place `PULLS`, because a link outside the core repositories is sealed for the hub and only a device with the workgroup key can open it.
  That a prompt of the hub itself tells a conflict the hub decides too (`guarded`).
- inputs: session state, prompt queue, deliverer lock, pause state, protected branches of the workgroup settings, the device's clock.
- hub knows today: `told_session_id` and the sealed notice of an ended session; the hub decides the start of a new session (`src/agent_hub/contexts/watch.py`).
- two devices differ: versions differ in when a session is woken or interrupted for a conflict and when a VM is resumed for it.
- verdict: moves
- why: the hub orders "hand this notice to this session now"; the device only reports whether the agent took it.
  Checking that the session's VM runs and delivering stay on the device.
- adr538: none (ADR-538 leaves the timing on the runner)
- risk: medium

### GB-48  For whom and with which identity the watch acts
- where: `src/agent_runner/github/watch.py` `_scope`, `_reader`, `_actor`, `_acting`, `_sealed_actor` (622-639, 732-740, 933-954, 1116-1127)
- names: `agent_runner.github.watch:_scope`, `agent_runner.github.watch:_reader`, `agent_runner.github.watch:_actor`, `agent_runner.github.watch:_acting`, `agent_runner.github.watch:_sealed_actor`
- kind: choose, policy-check
- decides: which person a read and a notice act for (the last turn's person while still a writer, else the person sealed into a relayed notice, else nobody: `actor_gone`), that the task owner must still write (`owner_gone`), and that a repository outside the workgroup's list is not read.
- inputs: the verified membership log, the session's last turn, the hub's relayed notice, workgroup settings.
- hub knows today: the membership log and the notice it relays; not the pick.
- two devices differ: with logs of different age a read uses a connection on one device that another device already refuses (rights difference).
- verdict: moves
- why: the central executor opens the identity and checks the acting person once, from the verified log.
- adr538: P4
- risk: high

### GB-49  Notice text, sealed short form and round bounds
- where: `src/agent_runner/github/watch.py` `NOTICE`, `_notice`, `_sealed`, `report`, `_unread`, `run_once` (848-889, 1462-1478, 1763-1778, 1804-1849)
- names: `agent_runner.github.watch:NOTICE`, `agent_runner.github.watch:_notice`, `agent_runner.github.watch:_sealed`, `agent_runner.github.watch:report`, `agent_runner.github.watch:_unread`, `agent_runner.github.watch:PARALLEL`, `agent_runner.github.watch:PAGE`
- kind: fallback, threshold
- decides: that the notice of a conflict is one fixed text (`NOTICE`, watch.py:848) bound only to the pull request, its branch, its base and the base tip, naming no files and no fork (`github.merge_base` names the files), so one prompt ID carries one text;
  that a sealed notice is built once per conflict, row and person; that 8 links are read at a time; and that an unreadable link is reported `checking`.
  The short form without files of a notice too long to seal (`_seal`) is gone with ADR-1316 P9a (#1965): the text never holds files.
- inputs: the pull request, its branch, its base and the base tip; the round's links.
- hub knows today: the sealed notice and the reported state.
- two devices differ: the same conflict carries a different text depending on which device hands it (the guest refuses one prompt ID with two texts).
- verdict: moves
- why: the text is built where the conflict is computed (central executor) and sent to the device as it is; `PAGE` is transport and `PARALLEL` a concurrency bound that leaves with the reads.
- adr538: P4
- risk: low

## Notes

- **ADR-538 P4 already moves the execution of almost everything here** (`github.*`, revocation, keeper reads, moved-target check, outcome reads).
  What it does **not** move are the decisions around it:
  - the tick and the timing (GB-40, GB-47, GB-08) - ADR-538 sections 2 and 6 keep "the timing of the round" on the runner by name;
  - which sessions and pull requests are looked at from the device's own journal (GB-07, GB-44);
  - the per-device memory of what was told (GB-06, GB-46);
  - the identity gap rules (GB-35).
    These need a package of their own or an amendment of P4.
- **Per-device state that breaks when a session moves devices** (implement together, as one "GitHub working state of a session" at the central side):
  `runner.merge_prep` and `runner.workspace_state` (GB-02), `runner.branch_keeper` with `runner.platform_prompt` (GB-46, GB-47), `runner.github_minted` (GB-34), `runner.github_selection` / `github_default` / `github_enablement` (GB-35), `runner.creation_post` (GB-24) and `watch.LOCAL` (GB-44).
  `runner.moved_target` (GB-06) and `moved_target.CANDIDATES` (GB-07) left the list with ADR-1316 P9b: the hub runs the check, and the table is no longer read or written.
- **Quota (GB-28 to GB-30) depends on a single place of all GitHub calls.**
  Budgets, meter, cache and flights are per daemon; they are only correct once one executor makes every request of an account.
  Until then two devices with one account each assume the full budget.
  Callers that read the quota for a decision: `moved_target._github` (GB-05), `watch._link_round` (GB-45), the keeper (group A, until ADR-1316 P9a), `operations/pipeline.py` (hold `github_quota`, `QUOTA_MARGIN_S`, `QUOTA_MIN_WAIT_S` - other group).
- **Hub code that already decides the same or the neighbouring thing**:
  - `src/agent_hub/contexts/watch.py`: assignment of links, kept state, `told_key`, relayed notices, start of a new session.
    GB-44 to GB-47 extend what this module already owns.
  - `src/agent_hub/github/identities.py`, `src/agent_hub/github/device_state.py`, `src/agent_hub/device/state.py`: choices, defaults and enablement that GB-35 only caches.
  - For the text rules, vendor names and migration numbers no hub counterpart was found; this rests on one search of `src/agent_hub` for the module names, not on a full read of the hub.
- **One version of each content rule.**
  GB-01, GB-04, GB-39, GB-41, GB-42 and GB-43 are pure rule code that gives different answers per runner version during a rollout.
  They should move as a unit with the write path, and `vendor_names.outgoing` must stay in the client that actually sends (the backstop is only as good as the one place every write passes).
- **Operator account (GB-09 to GB-12, GB-18)** disappears as one step: the operator's identity record replaces the token file, the user list, its audit, `foreign_copy` and `people.operator_account_id`.
  `revoke._operator_token` (GB-34) depends on the same file.
- **Device clock used for a decision**: `rebase.check` `when` (committer time, GB-32), `pulls._own` `creations.OWN_SKEW_S` (GB-24), `quota.Budget` windows (GB-28, GB-29), `watch._clean_since` and `_lost` (GB-46, GB-47), `snapshot.sweep` (GB-38, harmless).
- **Stays on the device after everything moved**: carrying ciphertext with a byte bound, delivering a prompt it was ordered to hand and reporting whether the agent took it, the checks of an untrusted archive where the device still reads one, and its own scratch disk (GB-38).
- **No item, by the rules of the inventory**: in `quota.py` the size bounds of `ResponseCache` (memory bound), `Flights` (transport mechanic), `Meter` and `endpoint_of` (measuring); in `tarsafe.py` the path, link, sparse and header checks of an untrusted archive (safety interlock);
  `op_prechecks.py` only maps each `github.*` type to its pre-check (the checks themselves are GB-19, GB-20, GB-41, GB-43 and group A); `requests.py` only registers `github.connect` (routing is the hub's, P1/P4); `pull_update.py` sends title, body, labels and draft as given (its result cut is GB-17).
- **Dependencies on group A files** (not read here, named where they carry the decision): `identity.resolve` / `usable` / `waiting_helps`, `fork.route` / `pull_route` / `ensure`,
  `keeper._client_data` / `compute` / `notice_of` / `recall` / `owner_writes` / `TICK_S` / `ACTIVE` (gone with ADR-1316 P9a), `commit.finish` (the 500 files / 10 MiB / 50 MiB limits), `commit.commit_identity`, `merge.checks_of`,
  `client.RateGate` / `low()` / `DEFAULT_RETRY_AFTER_S`, `app.AppTokens`.
- Line numbers refer to commit `c8fe59380480b3318b192d85976796de60c4e705`.
