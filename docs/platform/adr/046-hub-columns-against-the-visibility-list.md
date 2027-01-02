# ADR-046: Every hub column is classified against the list of what the hub sees

Status: Accepted (2026-11-22)

- [KONZEPT](../KONZEPT.md): 04 §7; 07 §2.1
- Deviates from DESIGN.md: no

## Context
- `04-crypto.md` section 7 lists exhaustively what the hub sees in plaintext; everything confidential (`00-overview.md`
  section 3) reaches it only as ciphertext (ADR-003).
  E2E-09 has to show "no deviation from section 7" for the real
  database (SCN-09).
- The schema of `02-data-model.md` section 2 had 410 columns in 48 tables on 2026-11-22.
  Most fall literally under a row of
  section 7; some hold metadata that section 7 names only by its purpose (scheduling, authentication, routing) or not at
  all (the hub's own migration bookkeeping).

## Decision
- `e2e/platform/checks/hub_columns.py` maps every column onto one category (`CATEGORIES`): a row of section 7, such as `ids`,
  `logs` or `tasks`; one that section 7 has no row for yet (`automations`, `billing`, `dates`, `outsidepulls` and
  `sprints`); `ciphertext` (sealed under
  keys the hub never holds); or `internal`.
  E2E-09 compares the live schema with the map in both directions,
  the SQL type with the content type, and every value of a checked content type (strings and JSON object keys) with
  the pattern of that type: tokens without white space or non-ASCII letters, and wider ones for `word` and `detail`
  (below).
  The run `hub/crypto and db` (below) and a unit test keep the map equal to the migrations, so a new column needs a
  classification.
- The categories of many columns, some with the reason.
  This list is not exhaustive: the map alone holds every column.
  - `device.os`, `device.arch`, `device.agent_version`, `device.capacity`, `vm.cpus`, `vm.memory_mib`, `vm.disk_gib`
    → **metrics**: capacity and platform facts of an execution device, the scheduler's input (`03-api.md`
    section 4.6.2) and shown on the device page; no user content.
  - `device_presence.inbox_drained` → **metrics**: the IDs of the scopes the device's last pull drained (the
    scheduler's input for inbox catch-up until ADR-819; still written and kept, no longer read by the placement,
    `03-api.md` section 4.6.2); content type `uuids` (`uuid[]`, no text to
    check).
  - `device.load_score`, `device.load_measured_at` and the table `device_load` (ADR-819) → **metrics**: the load measurements of an execution device
    and its current load score, the scheduler's input (`03-api.md` section 4.6.2) and shown on the device page;
    numbers, times and a code, no user content.
  - `session.agent_kind`, `session.agent_version`, `session.estimate_ms`, `vm.golden_version` → **tasks** (session
    state: which agent software runs, the countdown estimate).
  - `org.private`, `org.platform_access`, `org.rotation_pending`, `wg.is_default` → **logs** (projections of the signed
    membership and platform logs).
  - `device_request.*` / `device_response.*` routing fields (kind, state, IDs, times) → **operations** (a user-initiated
    platform action with type and state); the envelopes → **ciphertext** (HPKE to the device or the user).
  - `ceremony.*`, `request_nonce.*`, `browser_session.statement`, `passkey.transports`, `user_identity.recovery_id`
    → **auth** (challenges, replay nonces, the signed session statement, authenticator transports, the identifier
    derived from the recovery code - never the code); of `ceremony`, `user_id` is **ids**, `invite_id` **logs** and
    `pairing_id` **agents**.
  - `whiteboard_entry.level`, `whiteboard_entry.deleted` and the event references → **events** (header facts of the
    entry's events); `whiteboard_entry.notify` → **notifications**.
  - `schema_version.*` → **internal**: names and checksums of the hub's own migration files; no data about users,
    content or devices, so outside the scope of section 7.
  - Added on 2026-12-28, for tables whose columns had no entry, most of them created since migration `0060_github_enablement`:
    - `audit_count*`, `audit_piece_window`, `audit_prefix_count`, `audit_read_wait` → **audit**: counts of audit rows and rows waiting for their place in the chain.
    - `row_history` → **audit**: the former values of rows the hub overwrites or deletes (E-66); it holds nothing its tables did not hold.
    - `access_candidate*`, `access_pending`, `session_combination`, `task_combination`, `model_name`, `org_model_list`, `org_model_list_alive`, `wg_agent_default`, `org_task_handling`, `task_count`, `task_count_*`, `session_open_*`, `report_*`, `task_todo_item`, `urgency_*` → **tasks**: choices and counts derived from tasks and sessions.
    - `task_supervision`, `early_stop_event`, `moved_target_event`, `review2_fallback`, `child_jobs`, `child_prompt`, `model_retry_due`, `model_wake` → **tasks**: events and marks of a task's sessions.
    - `central_build*`, `central_secret`, `build_rule`, `relay_*`, `run_relay_*`, `run_placement`, `work_placement`, `work_start`, `workvm_assignment`, `test_vm`, `vm_image*`, `guest_link`, `host_*`, `launcher_*`, `mac_booking*`, `browser_live`, `browser_watch`, `request_binding`, `request_picture`, `sign_in_place` → **operations**: orders to devices and executors with their states.
    - `operation_count`, `operation_count_delta` → **operations**: counts of operations.
    - `github_budget_*`, `github_call_hour`, `github_limit_change`, `github_quota_wait`, `github_task_hour`, `hub_start`, `hub_wait`, `fleet_answer`, `device_vm_queue`, `device_decision*`, `fleet_work_mark`, `metric_latest`, `ops_item`, `session_figure*`, `task_figure`, `subscription_overview`, `subscription_usage_hour*`, `alert_state`, `alert_input` → **metrics**.
    - `cost_*`, `charge_cover`, `credit_origin`, `referral*`, `subscription_tier_*`, `unheld_cost_hour` → **billing**.
    - `org_unique_name`, `org_current_name`, `org_access_totals`, `list_total`, `list_total_due` → **logs**: the public name an admin chose for the links of the organization (ADR-2813), and totals.
    - `push_key`, `push_subscription` → **notifications**: the hub's push key and the address of a browser's push service (ADR-456).
    - `orchestrator_*` → **mainagents**; `mailbox_write`, `subscription_address*`, `org_rotation_record` → **credentials**; `step_confirmation`, `agent_proof` → **auth**.
    - `automation_*` → **automations** (ADR-906 section 8); `board`, `board_column`, `board_column_status` → **workflows** (ADR-906 section 3).
    - `subscription_transfer`, `subscription_transfer_item` → **credentials**: a job that moves subscriptions between a person and an organization (ADR-1892); `subscription_transfer.filter` is the filter of the job as text in the clear, such as a mail domain.
    - `topic_move`, `topic_move_scan` → **workflows**: the move of a topic's tasks to another workflow.
    - `step_wake_cursor` → **notifications**: how far the hub looked for the ends of steps nobody told (ADR-4685).
    - `device_ping_turn` → **notifications**: which pings left out of a device's full page the hub shows it now (ADR-4685 section 4).
    - `ci_handover` → **cichecks**: the hand-over of a check to another device (ADR-631 section 8).
    - `vault_send` → **vault**: the messages the hub held or allowed for an item (ADR-904 stage S2b).
    - `release_approval*`, `release_exception`, `release_request`, `release_review`, `release_todos_due` and `deploy_*` → **deploys**: also `release_fact` and `release_overview`, the facts of the release pull request and what its page shows of it (ADR-1821).
    - Section 7 also names these tables in its row on deploy approvals, but the map holds them by what they are: `release_canary` → **placement** (the canary task of a release request), `release_update` → **placement** (the update of a runner device in a release), `release_review_run` → **operations** (a review a person starts), `approval_passkey` → **auth** (a passkey).
    - `release_total*` → **corepulls**: how many organizations of a person keep a release, and in how many workgroups the person has a grant for it.
    - `pr_task_part`, `pr_part_total` → **contexts**: which tasks took part in a tagged pull request, when last, and how many they are; the tag says nothing of the pull request.
    - `pr_same_tag`, `pr_same_part`, `pr_same_total` → **contexts**: which tags of a workgroup devices named as one pull request, and the same tasks and number for all of them together.
    - `attention_org_total`, `attention_org_due` → **attention**: how many open tasks of a situation a person may read per organization, and which of these numbers wait for a count.
    - `attention_org_day`, `attention_org_done`, `attention_org_done_due` → **attention**: when the day of a person's browser begins, how many tasks the person may read per organization were closed since, and which of these numbers wait for a count.
    - `<table>_removed` → the row of its table: an archive holds the columns of its table with the order and time of the removal; `event_removed` holds a record of the removed event without its content.
    - `core_list`, `core_list_row`, `core_skip`, `core_skip_read` → **corelists**.
    - `ci_wait` → **cichecks**: per controller's device, workgroup and VM size, when the hub last had no device with room for a CI check (ADR-2852).
    - `ci_creation` → **cichecks**: per check run creation of a device's CI controller without an answer, the repository, the commit, the name of the check run and how often the hub lets it be sent (ADR-4550).
    - `ci_controller`, `ci_head`, `ci_check`, `ci_report` → **cichecks**: the heads the hub checks, the runs of their checks and the check runs that report them on GitHub, with the commands of the base branch and GitHub's short-lived download link (ADR-1316 P11).
    - The other `core_*`, `merge_*`, `auto_merge_*`, `pr_link_auto_merge`, `pull_record`, `pull_record_comparison`, `pull_finding`, `pull_person_wait`, `review_claim`, `ci_start`, `workflow_run_request`, `workflow_run_outside`, `wg_merge_constraints`, `wg_merge_constraints_state` → **corepulls**.
    - `pull_record_pull` → **outsidepulls**: the pull requests outside the core repositories, which the hub keeps in the clear by the last step of [the pull request records](../pull-request-records.md); section 7 has no row of its own for them yet.
      A row of `pull_record`, `pull_finding` or `pull_person_wait` may name one of them by its ID.
    - `context_start_failure` → **contexts**: checkpoints whose restored start failed.
    - `pr_link_state`, `pr_link_figure`, `pr_link_task_total` → **contexts**: the stored state, age class and person of each linked pull request, the figures of a workgroup's links and the number of links of a task's list (contracts/changes/PULLS-LINK-STATES.md).
    - `pr_link_outcome_booking`, `pr_link_outcome_compare`, `pr_link_outcome_compare_cycle`, `pr_link_outcome_compare_day`, `pr_link_outcome_report_day` → **contexts**: the outcome of the pull requests a session is linked to, as the hub books it and compares it (ADR-1316).
    - `measuring_setting` → **measuring**: per organization, the task that pays for the measuring VMs and the share of a device's VM memory they leave free, and the names of the test runs and endpoints that need a person before they are too old, with the reason and the pull request (ADR-2852).
    - `measuring_night` → **measuring**: per measured repository and night, whether it passed without a measuring run and the reason (ADR-2852).
    - `gh_*` → **webhooks**: the mirror the hub derives from the deliveries it keeps in the clear (ADR-2032).
    - `ops_source`, `ops_report` → **opssources**: the registered hub environments and live tests with the newest result of each (ADR-4755).
- The content type `clear` marks a name or text the hub holds in the clear by such a decision; its values are not made of tokens and are not checked.
  The values of `operator`, `hardware`, `host` and `entry` are not checked either.
- The content type `word` marks one word of printable ASCII, such as a model ID with `@`, a route with braces or `owner/name#number`; `detail` marks the detail of an audit row, whose strings may also hold spaces, as `agent_hub.audit.detail_schemas` bounds them.
- The run `hub/crypto and db`, which every new migration owes, compares the map with the migrated schema (`tests/platform/hub/db/test_column_map.py`), because `make platform-e2e` runs in no workflow and the map had fallen 3,158 columns behind.
- Values that fail the check are counted, never copied into the report (the report is an artefact).

## Consequences
- Section 7 stays the binding list; this ADR records how its rows cover the concrete schema.
  A later edit of section 7 may name these columns literally.
- E2E-09 and the run `hub/crypto and db` report a column without an entry, an entry without a column and a type or
  value that does not fit.
  A unit test refuses `internal` for any table but `schema_version` and a category that no column uses.
  Whether the category of an entry is right is for the review of the pull request that adds it.
- The check excludes free text with spaces or non-ASCII letters from the columns of a checked content type, except that
  `detail` allows spaces; a single ASCII word would pass, so the canary scan of E2E-09 remains the check for content.

## Alternatives considered
- Amending `04-crypto.md` section 7 in this package: the specification is owned by the planning documents, not by a
  scenario package; the classification is recorded here instead and can be folded in by a later specification update.
- A schema review by hand: not repeatable; a new column could slip in unclassified.

## Deviation from DESIGN.md
None beyond ADR-003.
