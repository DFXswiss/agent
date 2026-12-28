# ADR-046: Every hub column is classified against the list of what the hub sees

Status: Accepted (2026-11-22)

- [KONZEPT](../KONZEPT.md): 04 §7; 07 §2.1
- Deviates from DESIGN.md: no

## Context
- `04-crypto.md` section 7 lists exhaustively what the hub sees in plaintext; everything confidential (`00-overview.md`
  section 3) reaches it only as ciphertext (ADR-003).
  E2E-09 has to show "no deviation from section 7" for the real
  database (SCN-09).
- The schema of `02-data-model.md` section 2 has 410 columns in 48 tables.
  Most fall literally under a row of
  section 7; some hold metadata that section 7 names only by its purpose (scheduling, authentication, routing) or not at
  all (the hub's own migration bookkeeping).

## Decision
- `e2e/platform/checks/hub_columns.py` maps every column onto one row of section 7 (`ids`, `logs`, `auth`, `events`,
  `tasks`, `operations`, `metrics`, `notifications`, `audit`, `credentials`, `settings`), onto `ciphertext` (sealed
  under keys the hub never holds) or onto `internal`.
  E2E-09 compares the live schema with the map in both directions,
  the SQL type with the content type, and every text-like metadata value (strings and JSON object keys) with a token
  pattern without white space or non-ASCII letters; a unit test keeps the map equal to the migrations, so a new column
  needs a classification before it can merge.
- Columns that section 7 does not name literally, with their row:
  - `device.os`, `device.arch`, `device.agent_version`, `device.capacity`, `vm.cpus`, `vm.memory_mib`, `vm.disk_gib`
    → **metrics**: capacity and platform facts of an execution device, the scheduler's input (`03-api.md`
    section 4.6.2) and shown on the device page; no user content.
  - `device_presence.inbox_drained` → **metrics**: the IDs of the scopes the device's last pull drained (the
    scheduler's input for inbox catch-up until ADR-819; still written and kept, no longer read by the placement,
    `03-api.md` section 4.6.2); content type `uuids` (`uuid[]`, no text to
    check).
  - `device.load_score`, `device.load_measured_at` and the table `device_load` (`device_id`, `measured_at`,
    `cpu_use_pct`, `memory_use_pct`, `score`; ADR-819) → **metrics**: the load measurements of an execution device
    and its current load score, the scheduler's input (`03-api.md` section 4.6.2) and shown on the device page;
    numbers and times, no user content.
  - `session.agent_kind`, `session.agent_version`, `session.estimate_ms`, `vm.golden_version` → **tasks** (session
    state: which agent software runs, the countdown estimate).
  - `org.private`, `org.platform_access`, `org.rotation_pending`, `wg.is_default` → **logs** (projections of the signed
    membership and platform logs).
  - `device_request.*` / `device_response.*` routing fields (kind, state, IDs, times) → **operations** (a user-initiated
    platform action with type and state); the envelopes → **ciphertext** (HPKE to the device or the user).
  - `ceremony.*`, `request_nonce.*`, `browser_session.statement`, `passkey.transports`, `user_identity.recovery_id`
    → **auth** (challenges, replay nonces, the signed session statement, authenticator transports, the identifier
    derived from the recovery code - never the code).
  - `whiteboard_entry.level`, `whiteboard_entry.deleted` and the event references → **events** (header facts of the
    entry's events); `whiteboard_entry.notify` → **notifications**.
  - `schema_version.*` → **internal**: names and checksums of the hub's own migration files; no data about users,
    content or devices, so outside the scope of section 7.
  - Added on 2026-12-28, for the tables since migration 0060 whose columns had no entry:
    - `audit_count*`, `audit_piece_window`, `audit_prefix_count`, `audit_read_wait` → **audit**: counts of audit rows and rows waiting for their place in the chain.
    - `row_history` → **audit**: the former values of rows the hub overwrites or deletes (E-66); it holds nothing its tables did not hold.
    - `access_candidate*`, `access_pending`, `session_combination`, `task_combination`, `wg_agent_default`, `org_task_handling`, `task_count*`, `session_open_*`, `report_*`, `task_todo_item`, `urgency_*` → **tasks**: choices and counts derived from tasks and sessions.
    - `task_supervision`, `early_stop_event`, `moved_target_event`, `review2_fallback`, `child_jobs`, `child_prompt`, `model_retry_due` → **tasks**: events and marks of a task's sessions.
    - `central_build*`, `central_secret`, `build_rule`, `relay_*`, `run_relay_*`, `run_placement`, `work_placement`, `work_start`, `workvm_assignment`, `test_vm`, `vm_image*`, `guest_link`, `host_*`, `launcher_*`, `mac_booking*`, `browser_live`, `browser_watch`, `request_*` → **operations**: orders to devices and executors with their states.
    - `github_budget_*`, `github_call_hour`, `github_limit_change`, `github_quota_wait`, `github_task_hour`, `hub_start`, `fleet_answer`, `device_vm_queue`, `device_decision*`, `metric_latest`, `session_figure*`, `subscription_usage_hour*` → **metrics**.
    - `cost_*`, `charge_cover`, `credit_origin`, `referral*`, `subscription_tier_*`, `unheld_cost_hour` → **billing**.
    - `org_unique_name`, `org_current_name`, `org_access_totals` → **logs**: the public name an admin chose for the links of the organization (ADR-2813), and totals.
    - `push_key`, `push_subscription` → **notifications**: the hub's push key and the address of a browser's push service (ADR-456).
    - `orchestrator_*` → **mainagents**; `mailbox_write` → **credentials**; `step_confirmation` → **auth**.
    - `automation_*` (ADR-906 section 8) and the boards in **workflows** (ADR-906 section 4).
    - `gh_*` → **webhooks**: the mirror the hub derives from the deliveries it keeps in the clear (ADR-2032).
- The content type `clear` marks a name or text the hub holds in the clear by such a decision; its values are not made of tokens and are not checked.
- The run `hub/basics` compares the map with the migrated schema (`tests/platform/hub/test_schema.py`), because `make platform-e2e` runs in no workflow and the map had fallen 3,158 columns behind.
- Values that fail the token check are counted, never copied into the report (the report is an artefact).

## Consequences
- Section 7 stays the binding list; this ADR records how its rows cover the concrete schema.
  A later edit of section 7
  may name these columns literally; until then a column that fits no row (or only `internal`) is a deviation that
  E2E-09 and the unit test report.
- The token check excludes free text with spaces or non-ASCII letters from metadata columns; a single ASCII word would
  pass, so the canary scan of E2E-09 remains the check for content.

## Alternatives considered
- Amending `04-crypto.md` section 7 in this package: the specification is owned by the planning documents, not by a
  scenario package; the classification is recorded here instead and can be folded in by a later specification update.
- A schema review by hand: not repeatable; a new column could slip in unclassified.

## Deviation from DESIGN.md
None beyond ADR-003.
