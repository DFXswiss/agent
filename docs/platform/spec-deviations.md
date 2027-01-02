# As-built register: implementation vs. specification

Status: This register records, per specification document (`docs/platform/spec/00-overview.md` … `10-work-packages.md`) and per ADR, where the implementation on the integration branch refines, extends or deviates from the text.
The specification text stays the design; it is not rewritten to match every implementation detail.
Each row names the specification place, states what is built (with code evidence), and the work-package decision that settled it.
"Handling" is one of: `spec updated` (the specification text was changed by DOC-01 or, for the correction packages KOR-01 … KOR-11, ATS-03, DR-01 and LVT-01, by KOR-12), `as built` (refinement or extension;
the implementation is binding, the specification text is kept), `deviation` (conscious deviation, accepted with the stated reason) or `open defect` (the implementation is wrong and has to be corrected; the audit item or correction package is named where one exists).

State: integration branches of 2026-11-22 (agent `a8ffee50`, agent-core `524c716`, plus KOR-01 A-02, KOR-04 A-07, KOR-06, KOR-07 from agent-core `0a04761`), all work-package decisions up to SCN-08, swept by DOC-01; the correction packages KOR-01 … KOR-11, ATS-03, DR-01 and LVT-01 swept by KOR-12 (integration branches of 2026-11-23).
Later packages add their rows here when they change a specified behaviour.

Repository prefixes: `agent:` (runner, guest, doubles, images) and `agent-core:` (hub, web, contracts, E2E) precede paths.
Decision references read `agent: decisions/RUN-01.md #20`, meaning item 20 of `docs/platform/decisions/RUN-01.md` in that repository.
ADRs exist in both repositories and are cited by number only.

## KONZEPT – decisions of the client

- §: idea 44 ("Fehler/Neustart → Aufräumen")
  - As built: A runner restart adopts the work VMs of tasks and sessions (running ones keep running, stopped ones keep their disk); only run, browser and login VMs, cut-off starts and deletions and rows without an instance are deleted (agent: `src/agent_runner/workvm/manager.py`, `WorkVms.reconcile`/`_adopt`).
  - Source: ADR-059 addendum 5; owner's instruction for HOT-42
  - Handling: deviation
- §: rule E-55 (one account model, ADR-563)
  - As built: Specified, not built: only a passkey signs in in the browser and a passkey without PRF is refused (ADR-055); no email, password, passphrase or browser key file;
    an access key exists only as the agent key of an account of an agent alone, and whether an account has a passkey decides recovery, the replacement of the main orchestrator and the old confirmation form (`agent_hub/agents/store.py` `has_passkey`, `agent_hub/auth/recovery.py`);
    the crypto core of ADR-563 (slots, OPAQUE profile, access key, `method_sig`) exists since AUTH-02 in the hub reference, the runner copy and the web core, but no endpoint or screen uses it yet; the CSP already allows the WebAssembly of the OPAQUE library, `script-src 'self' 'wasm-unsafe-eval'` (ADR-019 as amended by ADR-563 §11.2, `agent_hub/http/headers.py`).
    The specification texts of ADR-563 (04 §4.16–§4.18, §5.14; 03 §4.1a; 06 §3.7; 11 §13) describe the target.
  - Source: ADR-563 §16
  - Handling: open defect until AUTH-08
- §: KONZEPT §10 (no execution by the session), §14.2
  - As built: Decision of the client of 2026-11-23 ("maximale Produktivität"): a session requests its own isolated Ubuntu work VM through `workvm.request` and may do anything inside it (root, internet, services, browser); inside the session sandbox nothing runs, as before.
    The VM is tight towards the device, other VMs and the internal network and holds no credential of the platform except the vault items the owner released for the task (ADR-904 decision 3; an SSH key so released stays on the device and reaches a job only as an agent connection, stage S1d; spec `13-work-vm.md`, threat model `security/work-vm-threat-model.md`).
  - Source: ADR-059; decisions/KOR-29.md
  - Handling: deviation

## 00 Overview

- §: §5.1, §5.2, §6, §7
  - As built: `docs/platform/` layout as built (entry `README.md`, runbooks, manual checks, this register); the per-package draft PRs of §6 are superseded by ADR-027 §1 (serial fast-forward merges, one draft PR per repository per milestone).
  - Source: ADR-027; DOC-01
  - Handling: spec updated
- §: §5, §5.1, §5.2, §6 (00-overview); 07 §3, §4
  - As built: One repository `DFXswiss/agent` instead of two: agent-core merged with its history, no path changes, one `contracts/`, one `docs/platform/`, one distribution with a `hub` extra, one coverage gate; the contract copy and its synchronisation are gone.
  - Source: ADR-061; decisions/INF-06.md
  - Handling: spec updated
- §: §5 (legacy imports of the runner)
  - As built: Besides the modules listed in §5 the runner imports `agent_cli.store.StoreError`, the error the sign-in mail reader of the login automation raises (as the legacy `newest_magic_link` does); the import-boundary test allows it.
  - Source: decisions/INF-06.md #4
  - Handling: as built
- §: §2, §5.2 (`deploy/monitoring/`; also ADR-018)
  - As built: There is no separate launchd plist for a textfile writer: the textfile is written by the runner daemon itself, whose LaunchDaemon comes from `agent-runner service install`; `deploy/monitoring/` holds alerting rules, dashboards, the patch, the test stack, the textfile install step (`textfile-dir.md`) and the inventory tile (agent: `deploy/monitoring/`).
  - Source: agent: decisions/MON-01.md #1
  - Handling: as built
- §: §5.2
  - As built: `docs/platform/` is a full copy of the specification (spec 00–10), all ADRs, the design document and the package decisions, identical in both repositories, not only the runner-relevant part (agent: `docs/platform/`).
  - Source: agent: decisions/FND-00.md #1; agent-core: decisions/FND-00.md #1
  - Handling: as built

## 02 Data model

- §: §2.2 `key_wrap`
  - As built: `org`/`wg` wraps of a removed recipient are deleted, `cred` wraps are kept; `GET /v1/me` lists their holders (agent-core: `src/agent_hub/orgs/append.py`, `src/agent_hub/me/routes.py`).
  - Source: agent-core: decisions/KOR-04.md #1
  - Handling: spec updated
- §: §4 `ping`
  - As built: Runner table `runner.ping` (migration 0008) added to the table of §4 (agent: `src/agent_runner/store/migrations/0008_ping.sql`).
  - Source: agent: decisions/RUN-14.md #5, #18
  - Handling: spec updated
- §: §4 `session`, `operation`, `prompt_event`
  - As built: The acting user (HOT-14, ADR-070; migration 0016): `prompt_event.author_id` (verified author of the prompt), `session.turn_actor` and `session.turn_open` (the acting user of the current turn), `operation.actor_id` (stamped at receipt) and the index `operation_child` (agent: `src/agent_runner/store/migrations/0016_acting_user.sql`).
  - Source: agent: decisions/HOT-14.md
  - Handling: as built
- §: §4 `session`
  - As built: `session.model_label` (`subscription`, `api_key`, `operator`, `platform`) and `session.model_key` (the access key of that access that can run out, `model.limits`; migration `0068_session_model_label`): the access the last resolution of `model.access` chose.
    `model_access` reports the organization's subscriptions (the operator's pool) as `subscription` like the owner's own one, and the binding to the pool is dropped while a session is suspended and not seen after a restart before the pool is built;
    the previous access of a resume is read from this column, and a `subscription` without a label and without a binding is unknown and reports no switch (agent: `src/agent_runner/store/migrations/0068_session_model_label.sql`, `model/access.py`).
  - Source: ADR-081 §5
  - Handling: as built
- §: §4 `operator_binding`
  - As built: Runner table `runner.operator_binding` (`session_id` PK, `file_name`, `bound_at`; migration 0013): the entry of the operator's pool a session is bound to, by its name `sub-<record ID>` (until 2026-12-27 also a token file) (agent: `src/agent_runner/store/migrations/0011_operator_binding.sql`).
  - Source: agent: decisions/KOR-23.md #3; ADR-052; ADR-538 section 5a
  - Handling: spec updated
- §: §4 `usage_pending`
  - As built: Runner table `runner.usage_pending` (`session_id` PK, `item` jsonb, `first_wall` double precision; migration 0029): the merged outbox body `usage` of a session (counters, cost basis, context figures, provider – no content) and the device wall clock of its first delta;
    written in the journal page's transaction, moved to the outbox after 10 s or when the session ended (agent: `src/agent_runner/store/migrations/0015_usage_pending.sql`, `model/merge.py`).
  - Source: agent: decisions/KOR-35.md #5.4; ADR-086 §3
  - Handling: spec updated
- §: §4 `subagent_instruction`
  - As built: Runner table `runner.subagent_instruction` (`operation_id` PK = instruction ID and prompt ID, `child_session_id`, `parent_session_id`, `actor_id`, `created_at`, `delivered_at`, `accepted_at`, `ended_at`; migration 0030): the instructions of a child session (its `subagent.request` and every `subagent.instruct`), handed over one per turn in the order of creation;
    no text (agent: `src/agent_runner/store/migrations/0030_subagent_instructions.sql`, `subagents/instructions.py`).
  - Source: ADR-088 §1
  - Handling: spec updated
- §: §1.4
  - As built: The writer role has only `SELECT` on `hub.schema_version` (deliberate tightening); otherwise `SELECT, INSERT` on [AO] tables and `SELECT, INSERT, UPDATE, DELETE` on the others (agent-core: `src/agent_hub/db/migrations/0001_hub.sql:726`).
  - Source: agent-core: decisions/HUB-01.md #7
  - Handling: deviation
- §: §2
  - As built: Follow-up migrations add hub tables and columns: `outbox_receipt` (`device_id`,`origin_seq`) PK, `item_kind`, `item_sha256`, `status` (`ok`|`rejected`), `error`, `received_at`, kept 7 days (ADR-030); `credential_notice` (`device_id`,`owner_id`,`kind`,`changed_at`) as source of `credentials_changed` (ADR-035); `metric_sample.received_at` and the one-row `metric_rollup_cursor`;
    `usage_daily` (`org_id`,`day`,`device_id`) PK with `cost_micro_usd` (ADR-037); `invite.pk_inv` (0007, ADR-043) and the ceremony kind `recovery_rotate` (0008, KOR-01) (agent-core:
    `src/agent_hub/db/migrations/0002_outbox_receipt.sql:9`, `0003_credential_notice.sql:11`, `0005_metric_rollup_cursor.sql:10`, `0006_usage_daily.sql:11`, `0007_invite_pk_inv.sql`, `0008_ceremony_recovery_rotate.sql`, `src/agent_hub/outbox/jobs.py:14`).
  - Source: agent-core: decisions/HUB-10.md #1; agent-core: decisions/HUB-10.md #22; agent-core: decisions/HUB-13.md #18; agent-core: decisions/HUB-16.md #1; agent-core: decisions/HUB-14.md #4; agent-core: decisions/KOR-01.md #3, #17; ADR-030; ADR-035; ADR-037; ADR-043
  - Handling: as built
- §: §2.4.1
  - As built: The main session is the newest session of depth 0; main `suspended`, `stopping` or `stopped` ⇒ task `idle`, `resuming` ⇒ `starting`; a follow-up prompt on a `closed` task reopens it (`closed_at` cleared) (agent-core: `src/agent_hub/sessions/derive.py:11`, `src/agent_hub/tasks/service.py:17`, `src/agent_hub/sessions/taskstate.py:146`).
  - Source: agent-core: decisions/HUB-09.md #9; agent-core: decisions/HUB-09.md #12
  - Handling: as built
- §: §2.5 `dedupe_slot`
  - As built: A slot is taken on `accepted` and released only on `failed`/`expired` of that operation; `rejected`, `denied` and `duplicate` never take a slot (agent-core: `src/agent_hub/operations/dedupe.py:12`).
  - Source: agent-core: decisions/HUB-12.md #10
  - Handling: as built
- §: §2.8 `metric_rollup`
  - As built: Concrete columns: `ts` = 5-minute bucket (multiple of 300 s), `device_id`, `samples`, `<gauge>_avg`/`<gauge>_max` for `cpu_ratio`, memory and disk used/limit, `free_vm_slots`, `free_mem_bytes`; newest value for `net_rx_bytes`, `net_tx_bytes`, `uptime_seconds`, `reachable`, `state` (agent-core: `src/agent_hub/db/migrations/0001_hub.sql:570-597`).
  - Source: agent-core: decisions/HUB-01.md #6; agent-core: decisions/HUB-16.md #3
  - Handling: as built
- §: §2.8 `quota_snapshot`
  - As built: `resets_at` is nullable (`resets_at: null` is a valid report) (agent-core: `src/agent_hub/db/migrations/0002_outbox_receipt.sql:24`).
  - Source: agent-core: decisions/HUB-10.md #17
  - Handling: as built
- §: §2.9 `action` list
  - As built: Concrete actions include `invite.lookup`, `invite.create`, `invite.revoke`, `invite.register`, `invite.release`, `invite.use`, `invite.expire`, `credential.rotate` and the hub-written `outbox.rejected` (outbox item rejected for content reasons) (agent-core: `contracts/enums/audit-actions.json:33-57`, `:225`, `:301`).
  - Source: agent-core: decisions/CTR-01.md #18; agent-core: decisions/HUB-10.md #9; agent-core: contracts/changes/HUB-10.md
  - Handling: as built
- §: §2.9 `audit_checkpoint`
  - As built: Text `agent-audit-head-v1\n<key>\n<seq>\n<hash>\n<published_at>` with `published_at` as `YYYY-MM-DDTHH:MM:SS.mmmZ`, raw 64-byte signature; the job checks every 60 s and writes when the newest checkpoint of the key is at least one hour old and the head advanced (advisory lock `742180103`) (agent-core: `src/agent_hub/audit/checkpoint.py:56`, `src/agent_hub/audit/jobs.py:22-24`).
  - Source: agent-core: decisions/HUB-01.md #11; agent-core: decisions/HUB-16.md #17
  - Handling: as built
- §: §2.9 (`detail`)
  - As built: Each row's detail is checked against its action's schema in `append_audit`; the `auth.*` actions carry `passkey_id` (the passkey reference also used as `target_id`; the plaintext word list refuses keys containing `credential`), `device.enroll` carries `device_kind` and optional `state` (agent-core: `src/agent_hub/audit/chain.py:132`, `src/agent_hub/auth/login.py:167`).
  - Source: agent-core: decisions/KOR-07.md #1–#3; agent-core: contracts/changes/KOR-07.md
  - Handling: as built
- §: §4 `golden`
  - As built: `image_digest` is the pinned base cloud image digest; the build inputs are recorded in `build.json.source_sha256` (agent: `src/agent_runner/vm/golden.py:174-175`).
  - Source: agent: decisions/VM-01.md #16
  - Handling: as built
- §: §4 `sync_state`
  - As built: Besides `pushed_origin_seq` and `hub_ws_last_connect` the store keeps the operator markers `sync_fatal`, `platform_stopped`, `org_stopped_<org hex>` and `device_revoked` (see `agent-runner doctor`) (agent: `src/agent_runner/sync/outbox.py:43`, `src/agent_runner/orgs/book.py:56-57`, `src/agent_runner/assignments/teardown.py:47`).
  - Source: agent: decisions/RUN-02.md #15; agent: decisions/RUN-02.md #24; agent: decisions/RUN-03.md #11; agent: decisions/RUN-06.md #15; agent: decisions/RUN-06.md #19
  - Handling: as built
- §: §4 (runner tables)
  - As built: Migrations 0002–0010 add `profile_event` (sealed latest profile/meta events, ADR-032), `prompt_event` (sealed verified prompts, ADR-033), `workgroup_settings` (sealed latest `settings.workgroup`), `operation_result` (verified `operation.result` events, ADR-041), `metric_pending` (samples waiting for the outbox, ≤ 48 h), `read_event` (sealed events for MCP reads,
    ADR-024) and `ping` (`id`, `session_id`, `kind`, `level`, `ref`, `created_at`, `sent_at`, `delivered_at`); 0009 adds `scope_id` to `profile_event` and its key, 0010 the scope queues `outbox_held` (ADR-047) (agent:
    `src/agent_runner/store/migrations/0002_profile_event.sql`, `0003_prompt_event.sql:6`, `0004_operation.sql:36,47`, `0005_metric_pending.sql:5`, `0007_read_event.sql:7`, `0008_ping.sql:6`, `0009_profile_event_scope.sql`, `0010_outbox_held.sql`).
  - Source: agent: decisions/RUN-04.md #25; agent: decisions/RUN-05.md #23; agent: decisions/RUN-07.md #1; agent: decisions/RUN-15.md #17; agent: decisions/RUN-08.md #4; agent: decisions/RUN-14.md #5; agent: decisions/RUN-14.md #18; agent: decisions/KOR-03.md; agent: decisions/KOR-08.md; ADR-032; ADR-033; ADR-041; ADR-047
  - Handling: as built
- §: §4 (`prompt_delivery`, `operation`, `device_request`)
  - As built: `prompt_delivery` adds `task_id`, `scope_seq`, `channel` (`start`|`prompt`), `attempts`; `operation` adds the pipeline columns `org_id`, `vm_id`, `pending_id`, `requested_at`, `idempotency_key`, `local_error`, `checked`, `registration`, `duplicate_of`, `child_session_id`, `result_event_id`, `retryable`, `answer`, `answered_at` and a state CHECK;
    `device_request` adds `last_seq` (agent: `src/agent_runner/store/migrations/0003_prompt_event.sql:21-24`, `0004_operation.sql:9-22`, `0006_device_request_seq.sql:5`).
  - Source: agent: decisions/RUN-05.md #23; agent: decisions/RUN-07.md #1; agent: decisions/RUN-09.md #6; ADR-041
  - Handling: as built
- §: §5 (guest tables)
  - As built: `journal` gains `acked_at`, `pending` gains `answered_at`; `prompt_registry` has `prompt_id` with PK (`session_id`,`prompt_id`) and an index on (`session_id`,`sha256`,`used_at`); new table `guest_meta(key PK, value)` holds the assignment and the broken flag (agent: `src/agent_guest/schema.sql:17,31-39,49,65-68`).
  - Source: agent: decisions/GST-01.md #13; agent: decisions/GST-03.md #15
  - Handling: as built
- §: §5 `ping`
  - As built: The guest `ping` table adds `level`, `ref`, `noticed_at` and a `kind` CHECK (`whiteboard.entry`, `subagent.finished`, `operation.finished`); the schema version stays 1 (agent: `src/agent_guest/schema.sql:53-62`).
  - Source: agent: decisions/RUN-14.md #9; agent: decisions/RUN-14.md #18
  - Handling: spec updated
- §: §5 (journal kinds)
  - As built: Journal bodies are defined in 03 §7.2 (the text points to §7.4); `metrics` = `{at,vm,sessions}` with the fields of `GET /v1/metrics`, VM level like `guest.error` (`session_id` null) (agent-core: `contracts/guest/journal/record.json:743-751`).
  - Source: agent-core: decisions/CTR-02.md #11
  - Handling: as built

## 03 API

- §: §9 (workgroup settings, repository-level checks)
  - As built: The `repositories` list is optional: empty (no settings event, or `repositories: []`) allows every repository the task owner's GitHub connection reaches, `github.list_repositories` marks them `allowed: true`; a non-empty list allows exactly its repositories as before (agent: `src/agent_runner/operations/settings.py`, `src/agent_runner/github/repos.py`).
    Runner only; hub, web client, contracts and golden unchanged.
  - Source: ADR-054; agent: decisions/KOR-30.md
  - Handling: spec updated
- §: §9 (GitHub connection, held operations)
  - As built: GitHub connects with the device flow of the GitHub App **or** an existing token (GitHub CLI login, personal access token) checked by the execution device;
    a `github.*` operation whose only failure is `github_not_connected` is held up to 15 min while the task owner is asked to connect in the task's chat, then continues by itself (agent: `src/agent_runner/github/device_flow.py`, `src/agent_runner/operations/`).
  - Source: ADR-065, ADR-066; agent-core: decisions/KOR-25.md
  - Handling: spec updated
- §: §9 (acting user, HOT-14)
  - As built: Replaced by ADR-636 (KONZEPT E-72): the acting user is kept for the audit only, so an operation without exactly one acting user (prompts of several people in one turn, a typed turn, no known author) runs with the task's access like any other; the immediate `github_not_connected` refusal is gone.
    The model access of a session (also a subscription or API key of the task owner) is not switched per instructing person; it stays the session's, chosen at its start (A15: consumption carried by the organisation; KOR-45/KOR-46).
    The harness line keeps naming the task owner's GitHub login.
    Held-operation flood limits count per session, not per person (agent: `src/agent_runner/credentials/acting.py`, `src/agent_runner/operations/pipeline.py`).
  - Source: ADR-070; decisions/HOT-14.md #5, #7
  - Handling: as built
- §: §9 (dedupe of writing GitHub types)
  - As built: `github.update_issue` has no dedupe fields: it sets values (state, title, body, labels), so a repetition changes nothing further; `github.create_issue` and `github.comment` dedupe on their content as concept §11 asks (agent-core: `contracts/ops/dedupe-fields.json`).
  - Source: agent-core: decisions/KOR-25.md #9
  - Handling: as built
- §: §9 (pull requests of a task, HOT-30)
  - As built: `github.update_pull_request` changes a pull request's title, text, draft state and labels; it has no dedupe fields (it sets values).
    Its draft change `true` is the runner's one GraphQL request (`convertPullRequestToDraft`), since GitHub's REST API cannot change the draft state; everything else stays REST (agent: `src/agent_runner/github/pull_update.py`, `src/agent_runner/github/client.py`).
    `draft` false is decided and written by the hub (check H3e, `agent_hub.operations.readying`, and the job `prflow.ready`, ADR-1939); the runner sends no `markPullRequestReadyForReview`.
  - Source: decisions/HOT-30.md
  - Handling: spec updated
- §: §4.6.3 (follow-up routing)
  - As built: Follow-ups of one task are serialised by a per-task advisory lock; the receipt time is read under the lock and is later than the newest main session (agent-core: `src/agent_hub/tasks/`).
  - Source: agent-core: decisions/KOR-06.md #1–#4
  - Handling: as built
- §: §4.1 `register/begin`, `register/finish`; `GET /v1/me`
  - As built: `inv_sig` at `register/finish` (ADR-043); `cred_holders` in `GET /v1/me` (agent-core: `src/agent_hub/auth/register.py`, `src/agent_hub/me/routes.py`).
  - Source: agent-core: decisions/KOR-01.md, KOR-04.md
  - Handling: spec updated
- §: §2, §1 (trusted proxy)
  - As built: `AGENT_HUB_TRUSTED_PROXIES`, `AGENT_HUB_FORWARDED_HEADER`: source of the per-source limits behind a trusted reverse proxy (agent-core: `src/agent_hub/http/pipeline.py`).
  - Source: agent-core: decisions/KOR-06.md #5–#10
  - Handling: spec updated
- §: §2 (process, names)
  - As built: Exactly one hub process per database (limits, streams, reminders and `metrics` frames are per process; several processes double reminders and frames); unknown `AGENT_HUB_*` names are refused (agent-core: `src/agent_hub/config.py`, `src/agent_hub/http/limits.py`).
  - Source: agent-core: decisions/HUB-15.md, HUB-16.md; AUD-01 D-03
  - Handling: spec updated
- §: §1 (conventions; also §4.8, §8.1)
  - As built: List responses (HTTP and MCP tool results) are always objects with a named array (`{"credentials":[…]}`, `{"workgroups":[…]}`, `{"tasks":[…],"next_before"}`), and single objects written as "→ record"/"→ task" are wrapped (`{"record":…}`, `{"task":…}`) (agent-core: `contracts/api/me-credentials-list.response.json:8`, `contracts/mcp/objects.json:364,405`).
  - Source: agent-core: decisions/CTR-01.md #7; agent-core: decisions/CTR-02.md #3
  - Handling: as built
- §: §1 (body limit)
  - As built: Bodies ≤ 1 MiB unless stated; 4 MiB for event batches, `POST /v1/orgs`, `POST /v1/orgs/{org}/log`, `POST /v1/wraps`, `POST /v1/me/credentials/rotate` and `POST /v1/device/outbox` (`413 size_exceeded`);
    any `Content-Encoding` is refused with `400 request_invalid` (agent-core: `src/agent_hub/orgs/routes.py:104,237`, `src/agent_hub/wraps/routes.py:79`, `src/agent_hub/credentials/routes.py:132`, `src/agent_hub/outbox/routes.py:31`, `src/agent_hub/http/pipeline.py:101`).
  - Source: agent-core: decisions/HUB-05.md #8; agent-core: decisions/HUB-02.md #13; agent-core: decisions/HUB-02.md #14
  - Handling: as built
- §: §1 (signed responses, hub)
  - As built: The hub signs every non-streaming response to a request whose signature it verified, including refusals such as 403/404/429/503 and `key_revoked` for a revoked device key (signature checked first, counts against the key limit);
    refusals before verification (`key_unknown`, `signature_invalid`, `time_skew`, `nonce_replayed`, gate 401, 413, early 400) are unsigned, also for browser session keys (agent-core: `src/agent_hub/http/pipeline.py:15,233,258`, `src/agent_hub/auth/gate.py:11-17,160-166`).
  - Source: agent-core: decisions/HUB-02.md #15; agent-core: decisions/SCN-03.md #22; agent-core: decisions/SCN-03.md #24
  - Handling: as built
- §: §1 (signed responses, browser)
  - As built: Browsers MUST verify: a 2xx is accepted only with a valid `agent-response-v1` signature and `Agent-Hub-Time` within 120 s (`time_skew`); unsigned answers are accepted only as errors for 400, 401, 413, 429 and 5xx, any other unsigned answer is `signature_invalid` (agent-core: `web/src/core/net/signedFetch.ts:39`, `web/src/core/net/responseCheck.ts:89`).
  - Source: agent-core: decisions/WEB-02.md #1
  - Handling: as built
- §: §1 (read log, scope)
  - As built: Every authenticated non-streaming `GET` that passes the gate appends `read.<resource>` (also when the route refuses it); `/v1/stream` and the WebSocket upgrade write none, nor do requests refused by the gate or the rate limit (agent-core: `src/agent_hub/http/routing.py:99-104`, `src/agent_hub/stream/routes.py:32`).
  - Source: agent-core: decisions/HUB-07.md #21b; agent-core: decisions/HUB-16.md #18; agent-core: decisions/HUB-02.md #21
  - Handling: as built
- §: §1 (read log, placement)
  - As built: A successful read is placed in the org, workgroup, task and session of the most specific ID it names (taken from the hub's rows); refused reads are not placed in any org; contradictory IDs stay as named (agent-core: `src/agent_hub/http/readlog.py:13,122-132`).
  - Source: agent-core: decisions/SCN-07.md #9
  - Handling: as built
- §: §1 (read log, delivery)
  - As built: Read-log rows are queued after the response and written in batches; a failed write keeps them and retries, at most `max_rows` are kept (the oldest are dropped and logged), and queued rows are lost if the process ends before the write: the read log is best effort (agent-core: `src/agent_hub/http/readlog.py:4-6,192-197`).
  - Source: agent-core: decisions/ACC-FINAL.md #8
  - Handling: deviation
- §: §1 (idempotency)
  - As built: An identical repeat returns the original result with `200` and `"replayed":true` only where the response schema has that field (org create, tasks, prompts, events, device operations, device outbox, device requests);
    platform and org invitations, enrollment and credential `PUT` return the original without the flag (agent-core: `src/agent_hub/platform/invites.py:66-70`, `src/agent_hub/device/enroll.py:235,272`).
  - Source: agent-core: decisions/HUB-04.md #18; agent-core: decisions/HUB-08.md #6; agent-core: decisions/HUB-11.md #5; agent-core: decisions/HUB-13.md #4
  - Handling: as built
- §: §1 (rate limits)
  - As built: Additional bucket for failed signatures: 30/min per source, an IPv4 address or an IPv6 /64 network (then `429` before the body and key lookup); root-signed requests share the browser limit of 600/min; the anonymous limit applies to `/v1/` only (agent-core: `src/agent_hub/http/limits.py:28,31,36-43`, `src/agent_hub/http/pipeline.py:270-277`).
    The outbox pacing (token bucket per device, ADR-048) is part of 03 §6.1 now.
  - Source: agent-core: decisions/HUB-02.md #18; agent-core: decisions/HUB-10.md #11; agent-core: decisions/KOR-13.md #2
  - Handling: as built
- §: §2 `HUB_KEY_ID`
  - As built: `HUB_KEY_ID` must be 3–63 characters of `[a-z0-9-]`, starting and ending with a letter or digit (`valid_key_id` of the reused signer) (agent-core: `src/agent_hub/config.py:362-364`).
  - Source: agent-core: decisions/HUB-02.md #1
  - Handling: as built
- §: §2 (configuration)
  - As built: Required without default: `PUBLIC_URL` (http/https, DNS host name, no path), `DATABASE`, `SIGNING_KEY`, `HUB_KEY_ID`, `PLATFORM_ROOT_KEY`, `HOST`, `MODEL_CATALOG`; empty counts as unset; an unknown `AGENT_HUB_*` variable (except `AGENT_HUB_TEST_*`) or a present `OWNER_DATABASE` stops the start (agent-core: `src/agent_hub/config.py:340-350`).
  - Source: agent-core: decisions/HUB-02.md #2; agent-core: decisions/HUB-02.md #3
  - Handling: as built
- §: §4.1 `GET /v1/config`
  - As built: `limits` = `request_body_bytes`, `event_batch_bytes`, `events_per_request`, `event_ct_bytes`, `terminal_ct_bytes`, `whiteboard_text_bytes`, `session_certificate_seconds`, `invite_user_seconds`, `invite_device_seconds`, `invite_max_seconds`, `device_request_seconds`, `subagent_max_depth`, `subagent_max_running`, `subagent_max_total`,
    `subagent_max_runtime_seconds` and the optional `subagent_max_task_live` and `subagent_max_device_waiting` (the subagent values are hub settings, 0 = no limit except those two, which have no 0, ADR-088 §2; `contracts/api/config.response.json`).
  - Source: agent-core: decisions/CTR-01.md #13; ADR-088
  - Handling: as built
- §: §4.1 `GET /v1/health`
  - As built: Checks the database (`SELECT 1`, 2 s timeout) and answers `503 unavailable` when it fails (agent-core: `src/agent_hub/health/routes.py:28`).
  - Source: agent-core: decisions/HUB-02.md #23
  - Handling: as built
- §: §4.1 `PUT /v1/me/bundles/{slot}`
  - As built: Replacing the `recovery` slot (with `new_recovery_id`) needs a fresh passkey `assertion` over a `recovery_rotate` ceremony (`POST /v1/me/recovery/begin`) or, without it, is allowed once after a finished recovery whose registration added a passkey (not the proof ceremony), by a browser session signed in with that passkey, else `403 forbidden`;
    a recovery ID of another user is `409 id_conflict`; `passkey:<id>` takes no `new_recovery_id`; a recovery ceremony with `hub_value` never registers a passkey (`400 ceremony_invalid`) (agent-core: `src/agent_hub/me/routes.py:188`, `src/agent_hub/me/recovery_code.py:144`, `src/agent_hub/auth/register.py:174`).
  - Source: agent-core: decisions/HUB-03.md #19; agent-core: decisions/KOR-01.md #10, #12–#16, #16a; AUD-01 A-14, B-06
  - Handling: spec updated
- §: §4.3 `GET /v1/orgs/{org}`
  - As built: The response carries `platform_access` (the browser needs it before `device_assign`, ADR-026) (agent-core: `contracts/api/org-get.response.json:14,126`).
  - Source: agent-core: decisions/CTR-01.md #14
  - Handling: as built
- §: §4.3 `GET /v1/platform/enrollments`
  - As built: → `{enrollments:[…],log:[…]}`: each enrollment carries `capacity`, and the required `log` is the whole platform log so the operator CLI can verify it against its root key (P1–P4) before appending (agent-core: `contracts/api/platform-enrollments.response.json:37,61-72`, `src/agent_hub/platform/routes.py`).
  - Source: agent-core: decisions/HUB-04.md #15; agent-core: decisions/CRY-02.md #18; agent-core: contracts/changes/CRY-02.md; agent-core: contracts/changes/HUB-04.md
  - Handling: as built
- §: §4.3 `POST /v1/platform/log`
  - As built: Additional hub rules: invitation expiry in the future and at most 30 days ahead (`request_invalid`), invitation IDs globally unused and `device_certify` not reusing a user or org device ID (`id_conflict`), `org_platform_access` only for an existing org (`not_found`); empty batch `log_empty`;
    wrong `seq` of the first entry `seq_conflict` (agent-core: `src/agent_hub/platform/log.py:139-158,170`).
  - Source: agent-core: decisions/HUB-04.md #3; agent-core: decisions/HUB-04.md #4; agent-core: decisions/HUB-04.md #5
  - Handling: as built
- §: §4.3 `POST /v1/orgs`
  - As built: `events` must be exactly of the kinds `org.profile`, `wg.profile`, `member.profile`, each at least once (`kind_not_allowed`/`request_invalid`); `platform_invite_id` on a non-private genesis is `400 request_invalid`; the genesis `pub` must be a registered identity; an identical repeat answers `replayed:true` (agent-core: `src/agent_hub/orgs/genesis.py:9-15,118,144-145`).
  - Source: agent-core: decisions/HUB-05.md #9; agent-core: decisions/HUB-05.md #10; agent-core: decisions/HUB-05.md #11; agent-core: decisions/HUB-05.md #12
  - Handling: as built
- §: §4.3 `POST /v1/orgs/{org}/log`
  - As built: Every entry must be authored by the caller (`by` = calling principal, else `403 forbidden`); `invite`, `invite_revoke` and device `accept` entries are refused here (`400 request_invalid`), they exist only through the invitation and enrollment endpoints (agent-core: `src/agent_hub/orgs/routes.py:251`, `src/agent_hub/orgs/append.py:83,177`).
  - Source: agent-core: decisions/HUB-05.md #2; agent-core: decisions/HUB-05.md #6
  - Handling: as built
- §: §4.3, §4.4 (log and event reads)
  - As built: `GET /v1/orgs/{org}/log`, `GET /v1/platform/log` and `GET /v1/scopes/{scope_id}/events` read `head` and the returned entries/events from one REPEATABLE READ snapshot, so a page never extends beyond the served head (agent-core: `src/agent_hub/orgs/routes.py:190`, `src/agent_hub/platform/routes.py:116`, `src/agent_hub/events/routes.py:118`).
  - Source: agent-core: decisions/HOT-02.md case A
  - Handling: as built
- §: §4.5 `GET …/device-candidates`
  - As built: Lists only certified, active platform devices not yet assigned to the workgroup (none without platform access of the org), online devices first, then the free figure while no online device lacks one, free memory and device ID (the free slots left with `contracts/changes/VM-SLOTS.md`); extra field `capacity_low` (agent-core: `src/agent_hub/workgroups/read.py:83-110`).
  - Source: agent-core: decisions/HUB-09.md #7
  - Handling: as built
- §: §4.6.1 step 1 (also 04 §5.9 step 4, 06 §4.3 step 1)
  - As built: The log batch carries `device_assign` with the `WK` and `OK` wraps only (W3 admits only `org`/`wg` wraps); the own `CK` wrap for the device follows separately and best effort via `POST /v1/wraps`, and catch-up offers the slot again (agent-core: `web/src/core/tasks/send.ts:220,334`, `web/src/core/org/devices.ts:350`).
  - Source: agent-core: decisions/WEB-04.md #2; agent-core: decisions/WCR-02.md #16; agent-core: decisions/WEB-07.md #6
  - Handling: as built
- §: §4.6.3 (hub)
  - As built: A new main session is also created after `stopping` and for a closed task (which the prompt reopens); a session still starting or `working` gets a `prompt` hint and the runner queues the prompt;
    `resume_from` is set only if the previous main session had already ended and runs on the same device (agent-core: `src/agent_hub/tasks/service.py:14-19`, `src/agent_hub/sessions/device_state.py:8,23`).
  - Source: agent-core: decisions/HUB-09.md #12; agent-core: decisions/HUB-09.md #23
  - Handling: as built
- §: §4.6.3 (carry-over)
  - As built: Undelivered prompts of a main session that ended `stopping`/`stopped` move to the next main session; a device-ended session with pending prompts gets its successor at once, without a new prompt (agent-core: `src/agent_hub/sessions/prompts.py:10-18`).
  - Source: agent-core: decisions/KOR-11.md; agent-core: decisions/KOR-06.md #1; AUD-02 NA-04
  - Handling: spec updated
- §: §4.6.3 (restarted sessions)
  - As built: A new main session of a task with an earlier session continues the original conversation from the task's context checkpoint (`claude --resume` with the same Claude session ID on any VM or device (on another device from the final checkpoint only when it is within the limit:
    a final checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the ADR-111 addendum of 2026-12-08, stays on the old device; the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is lost, or, without one, by the reported emergency path));
    the line pointing to `get_task_messages` remains only as the reported emergency path (agent: `src/agent_runner/contexts/restore.py`).
    Replaces the ADR-033 behaviour.
  - Source: agent-core: ADR-072; decisions/KOR-33.md
  - Handling: as built
- §: §4.9 (notification fan-out)
  - As built: "Active" sessions are those not `stopping`, `stopped` or `failed` (agent-core: `src/agent_hub/notifications/pings.py:4,27`).
  - Source: agent-core: decisions/HUB-15.md #16; agent-core: decisions/HUB-15.md #25
  - Handling: as built
- §: §4.11 `GET /v1/monitoring/overview`
  - As built: Every item of `devices`, `vms`, `sessions` carries `stale` (no sample or `latest` older than 60 s); sessions are listed while not ended or ended less than 15 min ago; pool and deleted VMs are not listed (agent-core: `src/agent_hub/monitoring/read.py:195,208,222`, `contracts/api/monitoring-overview.response.json:35,94`).
  - Source: agent-core: decisions/HUB-16.md #6; agent-core: decisions/HUB-16.md #7; agent-core: decisions/HUB-16.md #8; agent-core: contracts/changes/HUB-16.md
  - Handling: as built
- §: §5 (replay, resync)
  - As built: No replay when more than 1000 events per scope, 2000 in total or 4 MiB are due (then only `resync {reason:"replay_limit"}`); `resync` reasons `buffer_overflow` (also on bus loss or oversized frames), `hub_restart`, `replay_limit`; at most 256 cursors; buffer 4096 frames / 8 MiB (agent-core: `src/agent_hub/stream/sse.py:20-21,58-63,243-244`).
  - Source: agent-core: decisions/HUB-07.md #6; agent-core: decisions/HUB-07.md #8; agent-core: decisions/HUB-07.md #10; agent-core: decisions/HUB-07.md #11; agent-core: decisions/HUB-07.md #13; agent-core: decisions/HUB-07.md #14
  - Handling: as built
- §: §5 (client delivery; also 06 §1.3)
  - As built: The client starts a scope without cursor at the `hello` head (screens pull their own history), repairs gaps with at most one pull per scope per second, skips a scope more than 5000 events behind to `head − 5000`, and resets its cursor when the announced head is below it (agent-core: `web/src/core/net/sse.ts:26`).
  - Source: agent-core: decisions/WEB-02.md #7
  - Handling: as built
- §: §5 (query `terminal=`)
  - As built: If a watched session is not readable the hub refuses the whole stream with `404 not_found`; the client then drops the newest watched session and reconnects; any change of the watched sessions or of `monitoring=1` reopens the stream (agent-core: `web/src/core/net/sse.ts:10,333`).
  - Source: agent-core: decisions/WEB-05.md #9; agent-core: decisions/WEB-12.md #2
  - Handling: as built
- §: §5 (frame `session`)
  - As built: `session` = `{session,transition|null,usage?}`; `usage` is sent after every accepted `usage` outbox item, state frames carry none (agent-core: `contracts/ws/sse/objects.json:90`).
  - Source: agent-core: contracts/changes/HUB-14.md
  - Handling: as built
- §: §6.1 `GET /v1/device/pull`, `GET /v1/device/state`
  - As built: Pull → `{events:[{scope_id,scope_seq,received_at,event}],more}` (`more` = pull again); `rotation_pending` is a list of org IDs (agent-core: `contracts/api/device-pull.response.json:37-44`).
  - Source: agent-core: decisions/CTR-03.md #7; agent-core: decisions/CTR-03.md #9
  - Handling: as built
- §: §6.1 (outbox rejections)
  - As built: A rejected outbox item is acknowledged with `status:"rejected"` and audited as `outbox.rejected` (actor/device = pushing device, target `outbox_item/<origin_seq>`, detail `{origin_seq,item_kind,code}`, no org) (agent-core: `src/agent_hub/outbox/process.py:246`).
  - Source: agent-core: decisions/HUB-10.md #9
  - Handling: as built
- §: §6.1 (outbox `quota`)
  - As built: A quota snapshot is accepted only from the device that currently polls this owner (`quota_poll_owners`), otherwise the item is rejected (`403 forbidden`); a report older than the stored window is ignored; an `unavailable` report deletes the owner's windows fetched at or before it (KOR-05) (agent-core: `src/agent_hub/usage/outbox.py:18-21,102-110`).
  - Source: agent-core: decisions/HUB-14.md #12; agent-core: decisions/HUB-10.md #17
  - Handling: as built
- §: §6.1 `credentials_changed`
  - As built: `credentials_changed` lists owners with a pending credential notice (`credential_notice`) for this device; the notice is deleted per kind when the device re-reads it (agent-core: `src/agent_hub/credentials/notices.py`, `src/agent_hub/requests/device_state.py:4`).
  - Source: ADR-035
  - Handling: as built
- §: §6.2 (heartbeat; also 05 §2)
  - As built: Heartbeat providers `capacity`, `vms` (VM area) and `sessions` (session area): `sessions` lists at most 500 open sessions, oldest first, so the largest frame stays below the 64 KiB frame limit of both sides – the contract still allows 1000 per list, which would not fit one frame (deviation of contract and code, kept until a contract change;
    the former "sessions always empty" defect is closed by KOR-10); the hub validates only the format and uses no field of it (session states reach the hub through outbox transitions) (agent: `src/agent_runner/sessions/heartbeat.py:20`, `src/agent_runner/vm/heartbeat.py:28`; agent-core: `contracts/ws/device/objects.json`, `src/agent_hub/stream/ws.py:109`).
  - Source: ADR-028; agent: decisions/KOR-10.md #3; AUD-02 NA-09
  - Handling: deviation
- §: §7, §11 (guest errors)
  - As built: Guest control errors use `{error,detail?}` with the closed list of `contracts/guest/error.response.json` (`request_invalid`, `unauthorized`, `not_found`, `already_assigned`, `not_assigned`, `id_conflict`, `state_conflict`, `size_exceeded`, `path_invalid`, `sandbox_failed`, `unavailable`, `rate_limited`); a wrong method on a known path is `404 not_found`;
    `POST /v1/journal/ack` beyond the head is `409 state_conflict` (agent: `contracts/guest/error.response.json:10-23`, `src/agent_guest/journal.py:19`, `src/agent_guest/routing.py:216`).
  - Source: agent: decisions/GST-01.md #6; agent: decisions/GST-01.md #14; agent: decisions/GST-02.md #7; agent: decisions/GST-02.md #8; agent-core: decisions/CTR-02.md #4
  - Handling: as built
- §: §7.1 `POST /v1/assign`
  - As built: Idempotent for an identical `{vm_id,org_id,wg_id}` (answers `{}`); any other assignment is `409 already_assigned`; a broken VM is `409 state_conflict` (agent: `src/agent_guest/control_routes/assign.py:3-4`).
  - Source: agent: decisions/GST-01.md #20
  - Handling: as built
- §: §7.1 `GET /v1/metrics`
  - As built: `sessions[]` has the optional counters `oom_kills`, `hook_denies`, `hook_errors`, `sandbox_denials` (KOR-60), `egress_denied`, `model_input_tokens`, `model_output_tokens`, `model_request_bytes`, `model_response_bytes` (agent: `src/agent_guest/metrics.py:23,89,301`; agent-core: `contracts/guest/objects.json:153,189,213`).
  - Source: agent: decisions/RUN-15.md #1; agent: decisions/RUN-15.md #2; agent: decisions/KOR-60.md #9; agent-core: contracts/changes/RUN-15.md
  - Handling: as built
- §: §7.1 `PUT /v1/sessions/{id}/credential`
  - As built: Body `{upstream_base_url,auth_header,auth_value,extra_headers:[{name,value}],access,models_allowed:[{model_id,context_window}],budget?:{usd_per_day,spent_usd,journal_through?},provider_allowlist?}`;
    reserved header names are forbidden, `models_allowed` ≤ 64, `upstream_base_url` https or http to loopback only (agent-core: `contracts/guest/session-credential.request.json:28,64,68,92,116-118`).
  - Source: agent: decisions/GST-04.md #1; agent-core: decisions/CTR-02.md #7; agent-core: decisions/CTR-02.md #35; agent-core: contracts/changes/GST-04.md; agent-core: contracts/changes/KOR-10.md
  - Handling: as built
- §: §7.1 `files/export`
  - As built: The first tar member is `.agent-export-manifest.json`, canonical JSON `{files:[{path,size,sha256}],skipped:[{path,reason}]}` with reasons `symlink`, `special`, `unreadable`; `X-Manifest-Sha256` is its SHA-256 (agent-core: `contracts/guest/session-files-export.response.json:5`).
  - Source: agent-core: decisions/CTR-02.md #8
  - Handling: as built
- §: §7.2 (journal bodies)
  - As built: Additional fields: `session.state.harness_version?`, `session.output.truncated?`, `session.hook.rule?`, `usage.provider_outside_allowlist?`, `operation.request.local_check?` (`passed`|`rejected`) and `local_error?`; `prompt_refused.reason` ∈ {`unregistered`, `delivery_failed`}; new kind `metrics` `{at,vm,sessions}`;
    `guest.error.code` from a closed list (among others `credential_missing`, `gateway_route`, `hook_handler_failed`, `pending_expired`, `subagent_hook_seen`, `auth_failed`, `auth_rate_limited`) (agent-core: `contracts/guest/journal/record.json:37,151,256,407,486-496,743,776-786`).
  - Source: agent: decisions/GST-04.md #2; agent: decisions/GST-04.md #3; agent: decisions/GST-07.md #6; agent: decisions/GST-07.md #12; agent-core: decisions/CTR-02.md #11; agent-core: decisions/CTR-02.md #12; agent-core: decisions/CTR-02.md #13; agent-core: decisions/CTR-02.md #15; agent-core: contracts/changes/GST-07.md; agent-core: contracts/changes/GST-04.md;
    agent-core: contracts/changes/ATS-02.md
  - Handling: as built
- §: §7.2 `session.state`
  - As built: A `session.state` repeating the current state with a new `claude_session_id` is an ID update, not a transition (agent: `src/agent_guest/transcript.py:73`).
  - Source: agent: decisions/GST-05.md #8; agent: decisions/GST-05.md #19
  - Handling: as built
- §: §8 (session token; also 05 §4.6 item 1, §10.2)
  - As built: A session token is accepted only from the session's own UID (peer lookup), compared in constant time against the stored hash;
    per connecting UID up to 10 failures per 60 s answer 401 with `guest.error auth_failed`, then `auth_rate_limited` and `429 rate_limited` with `Retry-After` (ADR-044) (agent: `src/agent_guest/authguard.py:26-27,78`, `src/agent_guest/apisock.py:194`, `src/agent_guest/peer.py:60`).
  - Source: agent: decisions/ATS-02.md #9; agent-core: contracts/changes/ATS-02.md; ADR-044
  - Handling: as built
- §: §8 (MCP transport)
  - As built: `GET`/`DELETE /mcp` answer 405 with `Allow: POST`; only forwarded calls are journaled as pending records, refused calls are journaled as `platform.refused` (KOR-07), and pending rows expire after 1 h with `guest.error pending_expired` (KOR-02) (agent: `src/agent_guest/api_routes/mcp.py:57-58`, `src/agent_guest/journal.py:46`).
    A read or work VM call ends already at the end of its tool's only wait, with `guest.error pending_unanswered` (PENDING-UNANSWERED, `src/agent_guest/state.py`).
  - Source: agent: decisions/GST-04.md #17; agent: decisions/GST-04.md #21; agent: decisions/GST-04.md #27; agent: decisions/GST-07.md #10; agent: decisions/GST-07.md #11; agent: decisions/KOR-02.md #15; agent-core: decisions/KOR-07.md #9
  - Handling: as built
- §: §8 (MCP tool errors)
  - As built: Tool error codes are the closed list `params_invalid`, `not_found`, `forbidden`, `unavailable`, `timeout`; an unknown tool name is JSON-RPC error `-32602` (agent-core: `contracts/mcp/objects.json:1277-1286`).
  - Source: agent-core: decisions/CTR-02.md #17
  - Handling: as built
- §: §8 (reads with refused arguments)
  - As built: A read whose arguments the tool refused (`params_invalid`) or that failed inside the tool is audited (`failed`) but sends no `platform.read` event; rights refusals keep their event.
    This narrows RUN-08 decision 19 (agent: `src/agent_runner/subagents/controller.py:437`).
  - Source: agent: decisions/KOR-03.md #11; AUD-01 A-18
  - Handling: spec updated
- §: §8, §8.1 `get_notifications`
  - As built: `get_notifications` is answered by the guest and not forwarded; the guest journals `platform.read {tool,result_count}` and the runner records the `platform.read` event and the audit `read.session.get_notifications` as for a forwarded read;
    each delivered ping ID is also audited through `ping.delivered {via:"tool"}` (agent: `src/agent_guest/mcp_tools/get_notifications.py`, `src/agent_runner/session_api/journal.py`).
    `read_skill` is answered and journaled the same way (ADR-433 §4).
  - Source: agent: decisions/RUN-14.md #11; agent: decisions/RUN-14.md #15; agent: decisions/RUN-08.md #2; agent-core: decisions/KOR-07.md #9
  - Handling: as built
- §: §8.1 `list_operations`
  - As built: Lists only the operations of the own task that the session's device registered (`runner.operation`), newest first; `get_task` lists all operations of the task (agent: `src/agent_runner/queries/tools/list_operations.py:1-2`).
  - Source: agent: decisions/RUN-08.md #16
  - Handling: deviation
- §: §8.2 (hooks)
  - As built: Hook bodies accept unknown fields; a body that does not match its schema fails closed: PreToolUse `deny` with reason `input_invalid`, UserPromptSubmit block, other events `{}`; never an error response (agent-core: `contracts/mcp/hook-deny-reasons.json:30`).
  - Source: agent-core: decisions/CTR-02.md #22; agent-core: decisions/CTR-02.md #36
  - Handling: as built
- §: §8.3 H1, `local_check`
  - As built: H1 is split: unknown session `404 not_found`, session of another device `403 forbidden` (HTTP, nothing stored); an ended session (`stopped`/`failed`) or closed task is `denied` (`rights_denied`); a `stopping` session may register;
    H1 runs before the local check, and `local_check:"rejected"` is stored as `rejected` without H2–H6 (agent-core: `src/agent_hub/operations/register.py:21-22,126-129,257-261`).
  - Source: agent-core: decisions/HUB-12.md #1; agent-core: decisions/HUB-12.md #2; agent-core: decisions/HUB-12.md #3
  - Handling: as built
- §: §8.3 (registration request)
  - As built: `params_event` must be an `operation.params` event with `ref` = operation and the request's workgroup, task and session; `dedupe.epoch` equals the event epoch; `requested_at` at most 120 s ahead of the hub clock (else `400 request_invalid` with pointers) (agent-core: `src/agent_hub/operations/register.py:67-68,143-144`).
  - Source: agent-core: decisions/HUB-12.md #4
  - Handling: as built
- §: §9 (branch names)
  - As built: The branch rule implements `git check-ref-format --branch` completely: additionally no space, no `//`, no `/.`, no leading or trailing `.`, not `@` or `HEAD`, no component ending in `.lock`, ≤ 200 characters (agent-core: `contracts/ops/rules.json:22`).
  - Source: agent-core: decisions/CTR-02.md #25; agent-core: decisions/CTR-02.md #38
  - Handling: as built
- §: §9 (commit paths)
  - As built: Paths are relative with no empty, `.` or `..` segment, no `.git` segment anywhere (case-insensitive), no control character or backslash, ≤ 4096 characters; the same rule applies to guest file import/export paths (agent-core: `contracts/ops/rules.json:133-134`).
  - Source: agent-core: decisions/CTR-02.md #26; agent-core: decisions/CTR-02.md #37
  - Handling: as built
- §: §9 (secret patterns)
  - As built: Each secret prefix (`ghp_`, `gho_`, `ghu_`, `github_pat_`, `sk-ant-`, `sk-or-`) must be followed by at least 16 token characters (e.g. `gh[pou]_[A-Za-z0-9]{16,}`) (agent-core: `contracts/ops/rules.json:229,262,281`).
  - Source: agent-core: decisions/CTR-02.md #39
  - Handling: as built
- §: §9 (dedupe; also 04 §4.10)
  - As built: `subagent.request` dedupes on `sha256_hex(purpose ‖ 0x00 ‖ prompt)`; branch, ref or idempotency key that are not printable ASCII become `sha256:<hex>`; SHAs are lowercase; an idempotency key never replaces the fields of a type that has them (KOR-28);
    for types without dedupe fields (window "–") the key holds a slot for 24 h (agent-core: `src/agent_hub/crypto/dedupe.py:15,95`, `contracts/ops/dedupe-fields.json:14-15`, `src/agent_hub/operations/types.py:41-46`).
  - Source: agent-core: decisions/CRY-01.md #11; agent-core: decisions/CTR-02.md #24; agent-core: decisions/HUB-12.md #9; agent: decisions/KOR-28.md
  - Handling: as built
- §: §9 `github.commit`
  - As built: Limits count changed files only: ≤ 500 added, modified or deleted files, each added or modified file ≤ 10 MiB, ≤ 50 MiB together; path rule and secret scan apply to added and modified files only; a truncated tree listing is `size_exceeded` (agent: `src/agent_runner/operations/rules.py:45`, `src/agent_runner/github/commit.py:9,18-19`).
  - Source: agent: decisions/RUN-10.md #13; agent: decisions/RUN-10.md #14
  - Handling: as built
- §: §9 `github.create_branch`
  - As built: Both 409 and 422 "Reference already exists" at GitHub map to `branch_exists` (non-retryable); a retry that finds the branch at the resolved commit succeeds (agent: `src/agent_runner/github/branches.py:6,52-57`).
  - Source: agent: decisions/RUN-09.md #18; agent: decisions/DBL-02.md #3; agent: decisions/DBL-02.md #21
  - Handling: spec updated
- §: §9 `github.get_pull_request`
  - As built: Besides patches ≤ 1 MiB, the whole result is limited to 48 KiB of JSON, what a session reads in one answer (it fits one `operation.result` event of ≤ 256 KiB as well).
    The body is cut first and continued with `body_offset`/`body_next_offset`, then comments, files and title are cut before patches, flagged `truncated` (agent: `src/agent_runner/github/pulls.py` `RESULT_BUDGET`, `fit`, `window`, `follow`; 2026-12-18, PR 1681).
  - Source: agent: decisions/RUN-09.md #20
  - Handling: as built
- §: §9 `github.push` (commit check)
  - As built: The runner checks the commit only against succeeded `github.commit` operations of the task on its own device, `not_found` otherwise; a commit made on another device or before a store wipe is unknown (agent: `src/agent_runner/operations/checks.py:15,196`).
  - Source: agent: decisions/RUN-07.md #6
  - Handling: deviation
- §: §9 `github.push` (fast-forward)
  - As built: "Fast-forward only" is decided by the executor at the ref update (no force), not as a formal pre-check: result `failed` with `non_fast_forward`, `retryable:false`, never a local `rejected` (agent: `src/agent_runner/github/push.py:12-15,53`).
  - Source: agent-core: decisions/SCN-04.md #15
  - Handling: as built
- §: §9 (retry)
  - As built: Retryable failures are retried inside the operation three times with the delays 2 s, 8 s and 30 s (four attempts; the text names three delays); a `Retry-After` above 60 s ends the operation at once as `failed` with `retryable:true` (agent: `src/agent_runner/operations/pipeline.py:90,512-515`).
  - Source: agent-core: decisions/ACC-FINAL.md #8
  - Handling: deviation
- §: §10, §12 (text and size limits)
  - As built: Event body limits: names ≤ 200, descriptions ≤ 4096, `display_name`/`label` ≤ 100, `task.meta.title` single line ≤ 120, prompt text ≤ 64 Ki characters; credential record ct ≤ 64 KiB, invitation package ≤ 64 KiB, device request/response ct ≤ 256 KiB, identity bundle ≤ 1 KiB (agent-core: `contracts/events/objects.json:358-370`, `contracts/common.json`).
  - Source: agent-core: decisions/CTR-03.md #18; agent-core: decisions/CTR-01.md #23
  - Handling: as built

## 04 Crypto

- §: §3, §4.8, §5.1
  - As built: `user_invite.pk_inv`, label `invite-register\0`, registration proof `inv_sig` (agent-core: `src/agent_hub/crypto/invite.py`).
  - Source: ADR-043; agent-core: decisions/KOR-01.md
  - Handling: spec updated
- §: §1 (signed ciphertext)
  - As built: Signatures cover raw ciphertext bytes except the wrap signature of §4.2, which signs the canonical JSON containing the (strict, unique) b64u text, as §4.2 states literally (agent-core: `src/agent_hub/crypto/wrap.py:67`).
  - Source: agent-core: decisions/CRY-01.md #22
  - Handling: as built
- §: §1 (canonical JSON)
  - As built: Integers only within ±(2^53−1), larger values and floats are `header_invalid`; every string and key must be printable ASCII (0x20–0x7E), checked before type checks (`non_ascii`) (agent-core: `src/agent_hub/crypto/encoding.py:20,74-75`).
  - Source: agent-core: decisions/CRY-01.md #4; agent-core: decisions/CRY-01.md #21
  - Handling: as built
- §: §3 (code text)
  - As built: Checked in this order: alphabet before uppercasing (`invite_code_invalid`), length (`invite_code_length`, recovery codes `recovery_code_length`), zero trailing bits (`invite_code_invalid`); a recovery code with a wrong character is `invite_code_invalid` (agent-core: `src/agent_hub/crypto/invite.py:6,57`).
  - Source: agent-core: decisions/CRY-01.md #10; agent-core: decisions/CRY-01.md #20
  - Handling: as built
- §: §3 (labels)
  - As built: Runner-local sealing uses `nonce(12) ‖ AES-256-GCM` with `AAD = P ‖ "runner-storage\0" ‖ purpose ‖ "\0" ‖ context` for the purposes `outbox`, `scope_key`, `credential`; `runner-storage` thus also serves as an AAD label (agent: `src/agent_runner/crypto/storage.py:12,29,41-49`).
  - Source: agent: decisions/CRY-03.md #8; agent: decisions/CRY-03.md #9
  - Handling: as built
- §: §4.7 (rotation after self-`remove`)
  - As built: A member leaving by itself (`remove` with `subject == by`) sends no rotation: its R is recorded as `OrgState.pending` (hub `org.rotation_pending`) and the next principal with the rotate right performs it (agent-core: `src/agent_hub/log/batch.py:8`).
  - Source: agent-core: decisions/CRY-02.md #5
  - Handling: as built
- §: §4.7 (rules per type)
  - As built: Stricter than the text: no-op entries (`role` without change, `grant` with the same access, `ungrant` without explicit grant, repeated `device_assign`), user invitations naming the default workgroup and `grant` on the default workgroup are `log_rights`; the vectors pin this (agent-core: `src/agent_hub/log/verify.py:189,208,237`).
  - Source: agent-core: decisions/CRY-02.md #11; agent-core: decisions/CRY-02.md #12
  - Handling: deviation
- §: §4.8, §5.9 step 2 (`device_certify`, enrollment)
  - As built: `device_certify` additionally carries `agent_version`, `os`, `arch`, `capacity` (copied from the enrollment body so the signed text can be rebuilt); the enrollment body is `{device_id,kind,invite_id,pub,agent_version,os,arch,capacity}` with `enroll_sig`, `inv_sig` (agent-core: `contracts/common.json:2077-2153`, `src/agent_hub/log/platform.py:146`).
  - Source: agent-core: decisions/CRY-02.md #18; agent-core: contracts/changes/CRY-02.md
  - Handling: as built
- §: §4.8 (platform log entries)
  - As built: In the platform log `by` is the constant `platform-root`, and the `root` entry's `pub` is the single Ed25519 root key (b64u), not `{kem,sig}` (agent-core: `contracts/common.json:1993,2043`).
  - Source: agent-core: decisions/CTR-01.md #21
  - Handling: as built
- §: §5.11 (also 06 §11 job 3)
  - As built: Browsers create catch-up wraps only for the current epoch of a scope and only for slots the verified log confirms; older epochs are given only by a `grant` with history; the hub's offer is a hint (agent-core: `web/src/core/log/catchup.ts:92`).
  - Source: agent-core: decisions/WCR-02.md #8; agent-core: decisions/WEB-06.md #8
  - Handling: as built
- §: §6.1 L3, §9 (active hub)
  - As built: Platform devices pin the founder key on first use of the first verified copy (four conditions); residual risk: an active hub can invent a private org that uses a platform device (agent: `src/agent_runner/orgs/book.py:13-19`).
  - Source: ADR-040
  - Handling: as built
- §: §6.2 (platform log)
  - As built: Validity is per certification (`platform_seq`): re-certifying a decertified device needs a new invitation and never revives the earlier certification or its keys; a certified device is not certified twice; readers exclude ended certifications (agent-core: `src/agent_hub/log/platform.py:86-95`).
  - Source: agent-core: decisions/CRY-02.md #8; agent-core: decisions/CRY-02.md #19
  - Handling: as built
- §: §6.3 W3
  - As built: A wrap addressed to the device that fails W1/W2 only because its verified log is behind (`wrap_unauthorized`) is checked again when the relevant log heads advance; other refusals are final (agent: `src/agent_runner/reconcile/wraps.py:17,42,97-107`).
  - Source: agent: decisions/SCN-08.md #3
  - Handling: as built
- §: §6.4 E6, E3
  - As built: The E6 grace is inclusive (`now − rotated_at ≤ 600 s`, `rotated_at` = receipt time of the rotating entry); a future epoch is `epoch_stale`; an author that is not an active principal at `lh` is `author_not_writer`, checked before E3; E7 is mandatory at the hub (unknown session = `author_not_writer`) (agent-core: `src/agent_hub/log/events.py:37,208-216`).
  - Source: agent-core: decisions/CRY-02.md #14
  - Handling: as built
- §: §6.4 E7
  - As built: For device-authored session kinds the hub additionally requires the session to belong to the header's task and workgroup, else `author_not_writer` (agent-core: `src/agent_hub/events/store.py:141-145`).
  - Source: agent-core: decisions/HUB-06.md #7
  - Handling: as built
- §: §4.17 (password input)
  - As built: A password or passphrase enters OPAQUE (registration, login, KSF) as the UTF-8 bytes of its Unicode NFC form, in the hub reference, the runner copy and the web core alike, so a decomposed and a composed spelling of one password sign in alike;
    an empty text or one with a lone surrogate is `header_invalid` in every client step (agent: `src/agent_hub/crypto/opaque.py` `password_bytes`, `web/src/core/crypto/opaque.ts` `passwordText`;
    vectors `opaque.json#password.nfd` (the decomposed spelling gives the recorded record, `KE3`, session key and export key), `opaque.json#login_password_not_nfc_equal` (a password that is not NFC-equal fails), `opaque.json#<step>_empty_password`, `opaque.json#<step>_lone_surrogate_password`).
  - Source: AUTH-02 (`contracts/changes/AUTH-02.md`)
  - Handling: as built
- §: §4.17 (unknown client identities)
  - As built: The fake answer is deterministic per identity under the setup only in its OPRF part: the evaluated element (the first 32 bytes of `KE2`) depends only on the setup, the client identity and `KE1`, while `opaque-ke` 4 draws a fresh masking key, masking nonce and server key share for every answer, as it does for a real record;
    so the rest of a fake `KE2` differs between two probes exactly as that of a real one does, and a probe can tell neither apart (agent: `native/opaque/src/lib.rs` `server_login_start`; test `tests/platform/hub/crypto/test_opaque.py::test_the_fake_answer_is_stable_per_identity_only_in_its_oprf_part`).
  - Source: AUTH-02 (`contracts/changes/AUTH-02.md`)
  - Handling: deviation
- §: §10 (vectors)
  - As built: Vectors are generated by `contracts/tools/make_vectors.py`, a thin caller of `agent_hub.crypto.vectors`, which discovers sections in `agent_hub/<area>/vectors.py` and `contracts/tools/vectors_*.py` (not `agent_runner.crypto.vectors`) (agent-core: `src/agent_hub/crypto/vectors.py:4-8,1130`).
  - Source: agent-core: decisions/CRY-01.md #1; agent-core: decisions/CRY-02.md #1
  - Handling: as built

## 05 Runner

- §: §4.2, §4.3, §4.5, §5.3 (ADR-045)
  - As built: `CLAUDE.local.md` and `AGENTS.md` are protected like `CLAUDE.md` (policy, managed settings, skipped by the checkout); the session unit mounts an empty read-only `/run` with only its harness file bound in, instead of a tmpfs on the harness directory; the golden image disables the `iscsid` and `lxd-installer` sockets and sets `vm.memfd_noexec = 2`;
    the self-test also checks `memfd_exec` and `unix_sockets` (agent: `src/agent_guest/sandbox/settings.py`, `src/agent_guest/sandbox/unit.py:193`, `src/agent_guest/sandbox/probe.py:124,169`, `images/files/etc/sysctl.d/60-agent-guest.conf`, `images/provision/10-slim.sh:40`).
  - Source: ADR-045; agent: decisions/ATS-03.md
  - Handling: as built
- §: §2.2 step 6
  - As built: The cross reference for prompt delivery is §6.2 (was §6.4).
  - Source: DOC-01
  - Handling: spec updated
- §: §3.3, §3.3.1 (preferred VMs, HOT-48)
  - As built: A preferred VM is no longer taken "even when full": it gets the room check of new tasks, and a session that nothing live ties there (a main session without another working session of its task there; a resume with a complete checkpoint) moves to a VM with room or a new VM and continues from its checkpoint.
    Since ADR-364 addendum 1 a new session, a new subagent and a new main session of a working task all leave the VM; a resume tied to its VM (its task works there, or no complete checkpoint, or a resumed child) resumes there only with room for itself (`Room.takes_resume`), otherwise it waits (`code=vm_full`, `runner.alert vm_full_wait`) (agent:
    `src/agent_runner/vm/lifecycle.py` `_preferred`, `_takes_running`, `_stays`, `_closed_fallback`).
  - Source: ADR-075 addendum 6, ADR-364 addendum 1
  - Handling: spec updated
- §: §1.1 (supervisor)
  - As built: More than 10 restarts of a task within 60 s of that task's own run time (backoff waits do not count) terminate the daemon with exit 1; the backoff resets after a run of at least 60 s (agent: `src/agent_runner/supervisor.py:57,133-139`).
  - Source: agent: decisions/RUN-01.md #20
  - Handling: as built
- §: §1.1 (service)
  - As built: The plist `EnvironmentVariables` carry `AGENT_RUNNER_HOME`, `PATH`, `HOME` (the runner account's home) and every other `AGENT_RUNNER_*` setting that differs from its default (none is a secret); `UserName` comes from `--user` or `SUDO_USER`, root is refused (agent: `src/agent_runner/service.py:4,50,57`).
  - Source: agent: decisions/RUN-01.md #25
  - Handling: as built
- §: §1.1 (task list)
  - As built: Supervised tasks: `sync`, `ws`, `reconcile`, `inbox`, `vm-pool`, `vm-idle`, one `guestlink` task supervising one journal loop per running VM, `prompts`, `operations` (instead of `executor`), `requests`, `subagents`, `revocation`, `metrics`, `quota`;
    there is no `catchup` task, catch-up runs as reconcile step 80 (agent: `src/agent_runner/sessions/tasks.py:23`, `src/agent_runner/operations/tasks.py:53`, `src/agent_runner/catchup/reconcile.py:115`, `src/agent_runner/assignments/tasks.py:93`).
  - Source: agent: decisions/RUN-04.md #2; agent: decisions/RUN-03.md #1; agent: decisions/RUN-05.md #1; agent: decisions/RUN-06.md #1; agent: decisions/RUN-06.md #15; agent: decisions/RUN-07.md; agent: decisions/RUN-11.md #1
  - Handling: as built
- §: §1.2 `doctor`
  - As built: Fixed check order `os`, `lima`, `vz`, `postgresql`, `golden`, `landlock`, `login_cli` (KOR-20, next row), `hub`, `clock`, `textfile`, `test_mode` (warns when on), `sync` (reports the operator markers);
    `doctor --clear NAME` removes `sync_fatal`, `platform_stopped` or `org_stopped_<hex>` (not `device_revoked`), effective at the next daemon start (agent: `src/agent_runner/doctor/checks.py:117,325,340`, `src/agent_runner/doctor/cli.py:57`).
  - Source: agent: decisions/RUN-06.md #18; agent: decisions/RUN-06.md #19; agent: decisions/RUN-03.md #11; agent: decisions/RUN-02.md #15
  - Handling: as built
- §: §1.2 `doctor` `login_cli`, §11.2
  - As built: Beyond the 05 text: the lookup uses the `PATH` of the installed plist (the daemon's; without a plist the caller's); `relay.resolve` refuses a path that is no regular file;
    besides ok `version`, warn `version_mismatch` and fail `login_cli_missing` (also for a failure exit of `--version`) there are warn `version_unknown` (no answer within 10 s or no version in the output), warn `pin_missing` (`images/versions.json` unreadable) and ok `executable` (a different `LOGIN_ARGV`, not started);
    the version is compared with the pin of the golden build, not with the `ready` golden (agent: `src/agent_runner/doctor/checks.py:230`, `src/agent_runner/doctor/cli.py`, `src/agent_runner/login/relay.py:79`).
  - Source: agent: decisions/KOR-20.md #1–#5
  - Handling: as built
- §: §1.3, §1.2 `doctor`, §10.1, §10.2 (ADR-052)
  - As built until 2026-12-27: two settings `OPERATOR_SUBSCRIPTION_DIR` and `OPERATOR_SUBSCRIPTION_ORGS`, the binding of a session to a token file and the deferral of a file after a `429`.
    Since then a token file is no subscription (ADR-538 section 5a): both settings are ignored with a log line, and the doctor check `operator_subscriptions` warns while one is set.
    The pool step, the binding to an entry `sub-<record ID>` and the daemon task `operator_subscriptions` (every 2 s, a changed record version is provisioned again) stay (agent: `src/agent_runner/model/operator.py`, `src/agent_runner/model/gateways.py`, `src/agent_runner/model/tasks.py`, `src/agent_runner/config.py`, `src/agent_runner/doctor/checks.py`).
  - Source: agent: decisions/KOR-23.md #1–#7
  - Handling: spec updated
- §: §1.2 `image`
  - As built: Additional commands: `image build --tag TAG` (shared cache, `<prefix>golden-TAG`), `--test-model-port PORT` and `image adopt LIMA_NAME`, the latter two TEST_MODE only (`test_mode_required`) (agent: `src/agent_runner/vm/cli.py:8,68`).
  - Source: agent: decisions/SCN-01.md #1; agent: decisions/VM-01.md #13; agent: decisions/VM-01.md #15
  - Handling: as built
- §: §1.2 `service install`
  - As built: `service install --profile platform|org`: `platform` installs the `login` extra and Chromium for the runner account and sets `LOGIN_AUTOMATION=on`, `org` sets `off`; an explicit `AGENT_RUNNER_LOGIN_AUTOMATION` wins; failure `login_extra_install_failed` (agent: `src/agent_runner/cli.py:138`, `src/agent_runner/login/profile.py:3`).
  - Source: agent: decisions/RUN-13.md #17
  - Handling: as built
- §: §1.3 (configuration)
  - As built: A 24th setting `VM_PREFIX` (empty or `[a-z][a-z0-9-]{0,31}`, prefix of Lima instance names); any other unknown `AGENT_RUNNER_*` is `config_invalid`; numeric ranges CPUs 1–256, memory 1024–4194304 MiB, disk 5–65536 GiB, pool 0–64, idle 60–604800 s; `HUB_URL` and `PLATFORM_ROOT_KEY` are required for `run` and `service install` only (agent: `src/agent_runner/config.py:31,57,65,83`).
  - Source: agent: decisions/RUN-01.md #3; agent: decisions/RUN-01.md #4; agent: decisions/RUN-01.md #5; agent: decisions/RUN-01.md #10
  - Handling: as built
- §: §2 (outbox; also 03 §1)
  - As built: The start-to-start pacing of ADR-048 is part of §2.3 now; beyond it, a batch that waited for the interval is read again after the wait, so items committed meanwhile go with it (agent: `src/agent_runner/sync/push.py:52,323`).
  - Source: agent: decisions/SCN-01.md #2; agent: decisions/SCN-08.md #1; agent: decisions/KOR-13.md #1
  - Handling: as built
- §: §2.1 (org enrollment)
  - As built: When the lookup log contains platform devices (whose platform log only an active device can read), the log is anchored without signatures (hash chain, genesis, invitation) before `POST /v1/device/enroll` and fully verified right after, before anything is stored; old data gives `store_not_empty`;
    accepted risk: a hub can force this mode (agent: `src/agent_runner/enroll/org.py:16,221`).
  - Source: agent: decisions/RUN-06.md #3; agent: decisions/RUN-06.md #5
  - Handling: deviation
- §: §2.2 (reconcile steps)
  - As built: Steps carry order numbers 10×n plus a gate `revoked` (5, halts every run after revocation), `subagents` (55, stops unlisted or ended children) and `model` (75, renews or withdraws gateway credentials when the record version, the platform key or the org budget changed);
    since ADR-706 step 8 is `telegram` (75, after `model`: steps of one order number run by name) and catch-up step 9 keeps 80 (agent: `src/agent_runner/assignments/reconcile.py:28`, `src/agent_runner/subagents/reconcile.py:22`, `src/agent_runner/model/reconcile.py:39`, `src/agent_runner/telegram/reconcile.py:17`).
  - Source: agent: decisions/RUN-03.md #2; agent: decisions/RUN-06.md #15; agent: decisions/RUN-11.md #15; agent: decisions/RUN-12.md #9
  - Handling: as built
- §: §2.4 (device requests)
  - As built: Requests older than the kind's expiry (`EXPIRY_S`, 15 min; `EXPIRY_BY_KIND`: 12 h `terminal.attach`, 10 min `telegram.link`) or more than 120 s in the future are both `time_skew` (no "expired" code); transient refusals (`key_unknown`, users not yet served, future time) are audited once but not remembered (agent: `src/agent_runner/requests/service.py:12-13,459-492,535-538`).
  - Source: agent: decisions/RUN-09.md #2; agent: decisions/RUN-09.md #3
  - Handling: as built
- §: §2.4 (credential records)
  - As built: Refused credential records are logged, counted (`verify_failures`) and audited as `runner.inbound_rejected` with source `credential` (the deviation recorded by RUN-09 was corrected by KOR-07) (agent: `src/agent_runner/credentials/cache.py:14,205-213`; agent-core: `contracts/audit/runner.inbound_rejected.json:10-18`).
  - Source: agent: decisions/RUN-09.md #10; agent: decisions/RUN-09.md #24; agent-core: decisions/ACC-FINAL.md #9
  - Handling: as built
- §: §2.6 (deleted credentials)
  - As built: The contract has no remove form: a deleted credential (`404`) is purged and every gateway using it gets a provisioning with the placeholder secret `withdrawn` and an empty model allow-list;
    the session fails at once with `model_access_unavailable` and its guest session is stopped, unless it is a running main session on the owner's own access that another access allowed now takes over (moved there, ADR-081 §4 point 9); an unreadable key file or a fetch error keeps the provisioning (agent: `src/agent_runner/model/gateways.py:17-27,126-137,206-252`).
  - Source: agent: decisions/RUN-12.md #10
  - Handling: as built
- §: §3.1 (harden unit)
  - As built: The Lima default user (the runner account on the host, only member of `agent-ctl`) gets the image's own rule `90-agent-guest`, chosen at every boot from the Lima parameter `AGENT_GUEST_OPERATOR_ROOT` the runner hands over (the hub's decision `guest_operator_root` (ADR-820), true by default only for platform devices):
    root (`ALL=(root) NOPASSWD: ALL`) only for exactly `on`, otherwise the two guest service restarts and Lima's two reads; cloud-init's grant, group grants and other files that grant the user are removed, and a full grant of an earlier boot goes first on a boot that is not `on`; TEST_MODE goldens additionally keep their unchanged `91-agent-guest-test` (ADR-036);
    session users have no sudo rule (agent: `images/files/usr/local/lib/agent-guest/sudoers.in`, `sudoers-operator-root.in`, `harden.sh`).
  - Source: agent: decisions/SBX-01.md #7 and its addenda; ADR-465 section 6 and its addendum; ADR-036
  - Handling: as built
- §: §3.1 (guest install)
  - As built: Besides `agent_guest`, the JSON contracts including `mcp/tools/` (without fixtures, vectors, changes) are copied to `/opt/agent-guest/contracts` (agent: `src/agent_runner/vm/golden.py:10-11,73-74`).
  - Source: agent: decisions/VM-01.md #8; agent: decisions/SCN-04.md #3
  - Handling: as built
- §: §3.1 `build.json`
  - As built: `build.json` = `{built_at, claude_version, exec_paths_sha256, guest_version, landlock_abi, source_sha256, tui_start_ms}` (agent: `src/agent_runner/vm/golden.py:14,629,696`).
  - Source: agent: decisions/VM-01.md #9
  - Handling: as built
- §: §3.1 (golden naming)
  - As built: On a name collision `golden-<claude>-<guest>-<yyyymmdd>` gets suffixes `-2` … `-99`, then `golden_version_exhausted`; `--tag TAG` names `<prefix>golden-TAG` (agent: `src/agent_runner/vm/golden.py:478-485`).
  - Source: agent: decisions/VM-01.md #13
  - Handling: as built
- §: §3.1 (retiring goldens)
  - As built: A new `ready` golden retires all others at once (no new clones); `image retire` deletes one only when no non-deleted VM references it (`golden_in_use`) and never the current one (`golden_current`) (agent: `src/agent_runner/vm/golden.py:524,782`).
  - Source: agent: decisions/VM-01.md #19
  - Handling: deviation
- §: §3.2 (pool fill)
  - As built: Order is reversed: `GET /v1/health` until `unassigned` first, then the sandbox self-test (it needs port 7700) (agent: `src/agent_runner/vm/pool.py:340-345`).
  - Source: agent: decisions/VM-02.md #3
  - Handling: as built
- §: §3.4 (no slot)
  - As built: If the device has no room for the VM a pool VM is deleted first, then the LRU idle VM of another workgroup is stopped, else `capacity_exhausted` (agent: `src/agent_runner/vm/lifecycle.py:264-286`).
  - Source: agent: decisions/VM-02.md #11
  - Handling: as built
- §: §3.5 (lifecycle)
  - As built: An archived workgroup keeps its keys (stays readable); stopped orgs (rollback/fork) keep VM and keys; `cred` keys are deleted only on revocation;
    a decertified or revoked device (`key_revoked`, confirmed over 60 s) stops all sessions, deletes all workgroup VMs and scope keys and records `device_revoked` (agent: `src/agent_runner/assignments/teardown.py:9,47,91`, `src/agent_runner/assignments/tasks.py:10,32`).
  - Source: agent: decisions/RUN-06.md #12; agent: decisions/RUN-06.md #13; agent: decisions/RUN-06.md #14; agent: decisions/RUN-06.md #15
  - Handling: as built
- §: §4.1 (command line)
  - As built: The initial prompt follows `--` (`[--model <model_id>] [-- <initial prompt>]`) so a prompt starting with `-` is not parsed as an option (agent: `src/agent_guest/driver.py:117`).
  - Source: agent: decisions/GST-02.md #15
  - Handling: as built
- §: §4.3 (session user)
  - As built: `useradd` also creates no subordinate UID/GID ranges (`-K SUB_UID_COUNT=0 -K SUB_GID_COUNT=0`), otherwise `sandbox_failed` after 5 users (agent: `src/agent_guest/sessions.py:179,196-198`).
  - Source: agent: decisions/ATS-01.md #20
  - Handling: as built
- §: §4.3 (directories)
  - As built: `/srv/sessions/<id>` itself stays root-owned 0711; `work`, `home`, `home/.claude` belong to the session user (0700); `.claude.json` is pre-seeded at `home/.claude/.claude.json` (agent: `src/agent_guest/sessions.py:94`).
  - Source: agent: decisions/GST-02.md #4
  - Handling: as built
- §: §4.3 (`systemd-run`)
  - As built: `systemd-run --pty --unit=… --collect --quiet`, environment passed as `--setenv=KEY=VALUE` (agent: `src/agent_guest/sandbox/unit.py:235,283`).
  - Source: agent: decisions/SBX-02.md #9; agent: decisions/SBX-02.md #11
  - Handling: as built
- §: §4.3 (filesystem table)
  - As built: `InaccessiblePaths` additionally lists `-/run/dbus/system_bus_socket -/run/systemd/private -/run/systemd/transient` (unit environments of other sessions) (agent: `src/agent_guest/sandbox/unit.py:199`).
  - Source: agent: decisions/SBX-02.md #24
  - Handling: spec updated
- §: §4.3 (no Python after `execv`)
  - As built: Residual risk: via the ELF loader (`ld.so /usr/bin/python3.12`) an interpreter can still be started inside the unit, under the same Landlock, network and unit limits (Landlock does not check `mmap(PROT_EXEC)`); only a static launcher would remove it (agent: `tests/platform/guest_linux/test_unit_linux.py:115`).
  - Source: agent: decisions/SBX-02.md #25
  - Handling: deviation
- §: §4.4, §4.6 item 1 (token lookup)
  - As built: The API process keeps no session cache; it resolves every token via api.sock (`session.resolve {token_sha256, peer_uid}`) against the control process's in-memory table, the only copy (agent: `src/agent_guest/apisock.py:1-12`).
  - Source: agent: decisions/GST-01.md #9
  - Handling: as built
- §: §4.5 (self-test failure)
  - As built: The self-test runs as a Lima provisioning unit; a failure or missing result deletes the instance (pool fill) or fails the build; there is no setter for guest health `broken` (agent: `src/agent_runner/vm/pool.py:15-16,64,347`).
  - Source: agent: decisions/VM-02.md #2
  - Handling: as built
- §: §4.6 item 2, §5.3 rule 4 (path resolution)
  - As built: Paths are resolved by an own per-component resolver like realpath (≤ 40 links; any error ⇒ unresolvable ⇒ deny); the lexical form, `resolve(path)` and `resolve(lexical(path))` must all lie inside (agent: `src/agent_guest/policy.py:20-22`).
  - Source: agent: decisions/GST-03.md #3; agent: decisions/GST-03.md #4
  - Handling: as built
- §: §5.1 (handler timeouts)
  - As built: 10 s is only the default: model routes 610 s, `/mcp` 35 s, read tools 10 s, `get_operation`/`get_subagent_result` up to 33 s (agent: `src/agent_guest/api_routes/model.py:24`, `src/agent_guest/api_routes/mcp.py:26`, `src/agent_guest/mcp_tools/_forward/__init__.py:28,85`, `src/agent_guest/control_routes/pending.py:25`).
  - Source: agent: decisions/GST-01.md #11; agent: decisions/GST-04.md #12; agent: decisions/GST-04.md #20; agent: decisions/GST-04.md #27; agent: decisions/GST-07.md #2; agent: decisions/GST-07.md #3
  - Handling: as built
- §: §5.1 (port 7700 table; also 03 §7.1)
  - As built: Port 7700 also serves unauthenticated `GET /v1/health` → `{state:"ok",guest_version}` once the control process answered `hello`, else 503; used as reachability probe (agent: `src/agent_guest/api_routes/health.py:22`).
  - Source: agent: decisions/GST-01.md #12
  - Handling: as built
- §: §5.3 rules 3, 5, 6
  - As built: Brace and escaped variants of `/`, `~`, `..` and surrounding whitespace are denied; protected names match case-insensitively per path segment, also as last segment; existing non-directories with `st_nlink > 1` count as outside; the policy runs in the control process via `hook.pre_tool_use` (agent: `src/agent_guest/policy.py:196,219`, `src/agent_guest/control_routes/hooks.py:125`).
  - Source: agent: decisions/GST-03.md #1; agent: decisions/GST-03.md #5; agent: decisions/GST-03.md #6; agent: decisions/GST-03.md #7; agent: decisions/GST-03.md #8; agent: decisions/GST-03.md #9
  - Handling: as built
- §: §5.4 `normalise`
  - As built: Before the wrapper regex, Claude Code's escaping is undone (`<\/pasted_content` → `</pasted_content`, `<\pasted_content` → `<pasted_content`); the wrapper is also unwrapped when only surrounding whitespace lies outside it (agent: `src/agent_guest/prompts.py:43-49`).
  - Source: agent: decisions/ATS-02.md #12; agent: decisions/GST-03.md #16
  - Handling: as built
- §: §5.4 (prompt registry)
  - As built: Rows are keyed by `prompt_id`: same ID and text is idempotent, other text `409 id_conflict`, an already accepted ID `409 state_conflict`; a refused text gets a fresh UUIDv7 `prompt_id` (agent: `src/agent_guest/prompts.py`).
  - Source: agent: decisions/GST-03.md #17; agent: decisions/GST-03.md #18
  - Handling: as built
- §: §5.5 (fail-open)
  - As built: PreToolUse and UserPromptSubmit fail closed (deny `input_invalid` / block), other events answer 503; the fault switch `AGENT_GUEST_FAULT_HOOKS` (`500`, `open`) is honoured only in TEST_MODE goldens (agent: `src/agent_guest/fault.py`).
    Since KOR-40 the spec's fail-open is replaced: turn gate of the gateway and `hook_unavailable` (ADR-064).
  - Source: agent: decisions/GST-03.md #20; agent: decisions/GST-03.md #21; ADR-064
  - Handling: as built
- §: §5.5 (Stop, StopFailure; also §13)
  - As built: `Stop` and `StopFailure` turn a `working` session `idle`, also for subagents, followed by `SUBAGENT_STOP` callbacks (Stop only); `StopFailure` is journaled only as `session.hook`; for subagents the guest only signals completion and the runner ends the session (agent: `src/agent_guest/hook_addons/idle.py:1-24`, `src/agent_guest/control_routes/control.py:20`).
  - Source: agent: decisions/GST-06.md #14; agent: decisions/GST-06.md #15
  - Handling: as built
- §: §6.1 step 6 (TUI up)
  - As built: Claude Code sends no SessionStart hook; "TUI up" is the first pane or transcript output or the input box visible in `capture-pane` (ADR-029) (agent: `src/agent_guest/transcript.py:344-353`, `src/agent_guest/delivery.py:155`).
  - Source: agent: decisions/GST-05.md #8; agent: decisions/GST-06.md #9; ADR-029
  - Handling: as built
- §: §6.2 (delivery)
  - As built: Texts starting with `!`, `#`, `/`, `?`, `&` or containing tab or `@` are pasted; control characters other than LF/tab, invalid UTF-8 and texts that would run as bash or slash command are refused at once (`delivery_failed`) and their registry row is deleted; start/resume waits at most 120 s (agent: `src/agent_guest/delivery.py:83-87,174-176,400`).
  - Source: agent: decisions/GST-06.md #3; agent: decisions/GST-06.md #4; agent: decisions/GST-06.md #5; agent: decisions/GST-06.md #6; agent: decisions/GST-06.md #7; agent: decisions/GST-06.md #8
  - Handling: as built
- §: §6.3 (interrupt, suspend)
  - As built: Interrupt is accepted only in live states (else 409), sends one Escape and turns `working` into `idle`; a second interrupt within 2 s sends nothing; suspend is accepted only from `idle` and, since ADR-544, from `prompt_delivering` (a session waiting in its terminal, KONZEPT E-56), else `409 state_conflict` (agent: `src/agent_guest/control_routes/control.py:42,70-85`).
  - Source: agent: decisions/GST-06.md #11; agent: decisions/GST-06.md #12
  - Handling: as built
- §: §6.4 (files)
  - As built: Files over 10 MiB are neither hashed nor reported; files present at the first scan (imports) form the baseline and are not reported (agent: `src/agent_guest/scanner.py:47,302`).
  - Source: agent: decisions/GST-05.md #14; agent: decisions/GST-05.md #16
  - Handling: as built
- §: §7 (recorder)
  - As built: Offsets count from the session's first recording, excluding suspended or down time; control also keeps an asciicast v2 copy `terminal.cast` in the session base (root 0600) (agent: `src/agent_guest/recorder.py:10-18,49`).
  - Source: agent: decisions/GST-05.md #10; agent: decisions/GST-05.md #12
  - Handling: as built
- §: §8 (generated context block)
  - As built: The runner supplies org, workgroup, task, owner, rights and limits as `harness.context_markdown`; the guest appends `## Session` and, on restart, its line `- Restarted session: …` (agent: `src/agent_guest/harness.py`, `contracts/guest/sessions-create.request.json:29`).
  - Source: agent: decisions/GST-02.md #10
  - Handling: as built
- §: §9 (ping audit)
  - As built: Delivery is journaled (`ping.delivered`) and audited for every ping; for a hub ping (`whiteboard.entry`) the audit also marks the hub `session_ping` row, the runner's own pings (`subagent.finished`, `operation.finished`) are audited without a hub row (agent: `src/agent_runner/pings/journal.py:4-10`).
  - Source: agent: decisions/RUN-14.md #8; agent: decisions/RUN-14.md #16; agent-core: decisions/KOR-07.md #7
  - Handling: spec updated
- §: §10.1 (selection)
  - As built: Starting with `platform` access while the org's daily platform budget is spent fails the session with `budget_exceeded`, not `model_access_unavailable`; the owner's own access is never limited by the platform budget (agent: `src/agent_runner/model/access.py:13,40`, `src/agent_runner/sessions/start.py:23`).
  - Source: agent: decisions/RUN-12.md #6
  - Handling: as built
- §: §10.2 (gateway)
  - As built: No credential → `guest.error credential_missing` and the request is held up to 22 s for a new provisioning (report repeated every 10.5 s, ≤ 4 waiting per session), then 503 (KOR-09); provider errors → 502; more open model requests than half the handlers (measured on the VM, HOT-42;
    a request is open from the check until its answer ended, also while the rest of a platform answer the session stopped reading is read on) → 529 `overloaded_error`; bodies with OpenRouter routing fields → 400; `count_tokens` writes no `usage`;
    hop-by-hop, `cookie`, `proxy-*` and `expect` headers are stripped too and `Accept-Encoding: identity` is sent (agent: `src/agent_guest/gateway.py:118,636,797,799`, `src/agent_guest/gateway_credentials.py:73`).
  - Source: agent: decisions/GST-04.md #3; agent: decisions/GST-04.md #10; agent: decisions/GST-04.md #11; agent: decisions/GST-04.md #12; agent: decisions/GST-04.md #13; agent: decisions/GST-04.md #14; agent: decisions/GST-04.md #15; agent: decisions/GST-04.md #24; agent: decisions/GST-04.md #25; agent: decisions/KOR-09.md
  - Handling: as built
- §: §10.2 (query parameters)
  - As built: Only the query parameter `beta` is forwarded upstream; all others are dropped (agent: `src/agent_guest/gateway.py:138,791`).
  - Source: agent: decisions/ATS-02.md #10
  - Handling: as built
- §: §10.6 (`quota_unavailable`)
  - As built: The first 401/403 is reported as outbox `quota {owner_id,unavailable:true,fetched_at}`; the hub deletes the owner's older windows and `GET /v1/me/quotas` answers none (the agent tool says "not available"; the web reads the own subscription from "My subscriptions" since ADR-642) (agent: `src/agent_runner/quota/subscription.py:188-192`;
    agent-core: `src/agent_hub/usage/outbox.py:108-110`).
  - Source: agent: decisions/RUN-12.md #17; agent-core: decisions/KOR-05.md; AUD-01 B-18
  - Handling: spec updated
- §: §10.6 (polling device)
  - As built: The hub picks the online device with the newest runner, among equals the one with the smallest ID, among the devices eligible for the owner's `CK` (`device/state.quota_poll_owners`, authoritative); a device that is not online polls for nobody (agent-core: `src/agent_hub/usage/polling.py:7-10,40`).
    Since ADR-538 step P2 the election runs among the central executors that take the measurement only, for every owner one of them is eligible for (03-api.md §4.16a).
    Among those executors the smallest ID decides; the newest runner comes first only without one (ADR-1027 §2).
  - Source: agent-core: decisions/HUB-14.md #11
  - Handling: as built
- §: §11.1 (one active request)
  - As built: At most one active root request of each kind per user per device: a newer root replaces the older chain (`failed`, a `reconcile {}` hint precedes the `request` hint); follow-ups are bound to the active root with `expires_at` not later than the root's (agent-core: `src/agent_hub/requests/routes.py:13-14`, `src/agent_hub/requests/device_state.py:4`).
  - Source: ADR-035
  - Handling: as built
- §: §11.2 step 5, §11.3 (`email`)
  - As built: The CLI never reports an e-mail, so the relay stores `email:null`; after a successful mailbox automation the address of the `mailbox` credential is stored and reported (agent: `src/agent_runner/login/requests.py:16,134-135,182`).
  - Source: agent: decisions/RUN-13.md #9
  - Handling: as built
- §: §11.3 (page recognition)
  - As built: The mailbox automation recognises the authorize pages by the markers of the auth-page double (`body[data-page=…]`, `#authorization-code`); against the real pages it fails over to the setup-token relay at the first step, so production uses the relay until the recognition is adapted with a live login by a person (agent: `src/agent_runner/login/automation.py:18-20`).
  - Source: agent-core: decisions/ACC-FINAL.md #8
  - Handling: deviation
- §: §12.1 `github.checkout` (extraction)
  - As built: Safe extraction keeps regular files and directories only: symlinks, hardlinks, devices and FIFOs are skipped and counted, never created; absolute, `..` and `.git` paths reject the archive (`path_invalid`); more than 512 MiB is `size_exceeded` (agent: `src/agent_runner/github/tarsafe.py:9-13,106,130`).
  - Source: agent: decisions/RUN-10.md #9; agent: decisions/ATS-02.md #4
  - Handling: as built
- §: §12.1 (redirects)
  - As built: Tarball redirects may also go to `<web origin>/codeload/…` when the web URL serves codeload itself, as the GitHub double does (agent: `src/agent_runner/github/client.py:196-204`).
  - Source: agent: decisions/DBL-02.md #2
  - Handling: as built
- §: §12.1 (`Accept` header)
  - As built: The two device-flow form requests to the web host carry `Accept: application/json` and no token; all API requests keep `application/vnd.github+json` (agent: `src/agent_runner/github/client.py:356-358`).
  - Source: agent: decisions/DBL-02.md #12a
  - Handling: as built
- §: §13 (one-shot subagent)
  - As built: **Superseded by ADR-088 (KOR-45):** a child keeps running across instructions; the one-shot end below remains only for children whose VM runs a guest before ADR-088.
    Former behaviour: when the child becomes `idle` the runner stops it after a 2 s grace (`stopped`, final text = last assistant message from the outbox drafts, ≤ 64 KiB); a turn ending with `StopFailure` ends it `failed` `agent_exited`;
    the runner enforces 30 min from creation (`failed` `runtime_exceeded`), the unit's `RuntimeMaxSec` is the second line (agent: `src/agent_runner/subagents/controller.py:14-17,80,268-288`, `src/agent_runner/subagents/rules.py:18,20`).
  - Source: agent: decisions/RUN-11.md #7; agent: decisions/RUN-11.md #8; ADR-038
  - Handling: as built
- §: §11.4, §12.1 (ADR-015)
  - As built: Second way to connect GitHub beside the device flow: on a platform device the operator's token file and approved users connect those users at once;
    repositories of such a token are the account's (`GET /user/repos`), not an App installation's, and the workgroup allow-list, when set, stays the boundary (without one the account's access, ADR-054) (agent: `src/agent_runner/github/operator.py`, `src/agent_runner/github/device_flow.py`, `src/agent_runner/github/repos.py`).
  - Source: ADR-053; agent: decisions/KOR-27.md
  - Handling: deviation

## 06 Web

- §: §11 job 5
  - As built: Holders in `cred_holders` that no verified log entitles count as losses and trigger the `CK` rotation (agent-core: `web/src/core/jobs/credential-rewrap.ts`).
  - Source: agent-core: decisions/KOR-04.md #2–#4
  - Handling: spec updated
- §: §10.2 (SRI of lazy chunks)
  - As built: Integrity of every script and stylesheet under `/assets/` is fixed in `index.html` (`<meta name="asset-integrity">`); the preload helper loads lazy chunks and their CSS with `integrity`, fail closed, and the build fails on an unchecked `import()`;
    browser test in Chromium only, Safari/Firefox on the manual checklist (agent-core: `web/build/sri.ts`, `web/src/core/assets/integrity.ts`, `web/e2e/lazy-integrity.spec.ts`).
  - Source: AUD-01 A-08; agent-core: decisions/WEB-13.md; agent-core: decisions/KOR-04.md #6–#7
  - Handling: spec updated
- §: §5.1 (task owner)
  - As built: The task list shows as owner the signer of the first verified `task.meta` of the task; the hub's `owner_id` is not used, so a hub can withhold the owner but not forge one (agent-core: `web/src/core/tasks/directory.ts:121`).
  - Source: AUD-01 A-16; agent-core: decisions/KOR-04.md #8
  - Handling: as built
- §: §2.1 (Markdown)
  - As built: Besides `skipHtml` and `http(s):`/`mailto:` links, images are rendered as links (no foreign images) and links open with `target="_blank"` (agent-core: `web/src/ui/task-tabs/chat/Markdown.tsx`).
    GFM (`remark-gfm`) is used since ADR-104 and recorded in §2.1.
  - Source: agent-core: decisions/WEB-05.md #8, ADR-104
  - Handling: as built
- §: §2.1 (tests)
  - As built: Additional dev dependency `@axe-core/playwright` 4.14.0: an accessibility check on every route fails on `serious`/`critical` findings (agent-core: `web/package.json:34`).
  - Source: agent-core: decisions/WEB-13.md #1
  - Handling: as built
- §: §2.2 `i18n/`, §2.5 item 2
  - As built: Flat catalogs per area `core/i18n/catalog/<area>.<locale>.json` with keys `<area>.<key>`; the error catalog `errors.<locale>.json` is generated from `contracts/enums/` and `web/scripts/error-texts.json` (agent-core: `web/src/core/i18n/catalog/`, `web/src/core/i18n/errors.en.json`).
  - Source: agent-core: decisions/WEB-01.md #15; agent-core: decisions/WEB-01.md #16
  - Handling: as built
- §: §2.2 `persist/`
  - As built: Besides IndexedDB, a non-secret UI preference is kept in `localStorage` (`agent-platform.last-org.<user>`); the reminder flag `agent-platform.recovery-unconfirmed.<user>` of older clients is deleted at sign-in (agent-core: `web/src/core/account/prefs.ts`).
  - Source: agent-core: decisions/WEB-03.md #12; agent-core: decisions/KOR-22.md #4
  - Handling: deviation
- §: §2.4 `/o/:org/devices`, §7.3
  - As built: All device controls are admin-only (log rule; in a private org the only writer is the admin); org devices can additionally be assigned to further workgroups; no candidate preselection (agent-core: `web/src/ui/screens/devices/DevicesScreen.tsx:104`, `web/src/core/org/devices.ts:318`).
  - Source: agent-core: decisions/WEB-07.md #2; agent-core: decisions/WEB-07.md #6
  - Handling: as built
- §: §3.1 `org_verify`
  - As built: If the log contains platform devices, the anonymous invitee only anchors it without signatures (unbroken hash chain to the served head, package head on the chain, genesis/founder, `invite` entry ≤ package head); full verification with the platform log follows after sign-in, before `accept`;
    expiry is not checked against the browser clock (agent-core: `web/src/core/account/join.ts:9-11,106`).
  - Source: agent-core: decisions/WEB-08.md #3; agent-core: decisions/WEB-08.md #4
  - Handling: as built
- §: §3.1.1, §11 job 6
  - As built: The `accept` batch carries the self-wraps of the current package epochs and the `member.profile` event atomically; job 6 only stores self-wraps of older package epochs and sends a deferred `member.profile` if `OK` rotated since the invitation (agent-core: `web/src/core/account/join.ts:14,300-317`, `web/src/core/jobs/self-wraps.ts:1-6`).
  - Source: agent-core: decisions/WEB-08.md #5; agent-core: decisions/WEB-08.md #7; agent-core: decisions/WEB-08.md #8; agent-core: decisions/WEB-08.md #9
  - Handling: as built
- §: §3.2 (recovery code in `/settings`)
  - As built: `/settings` creates a code (or a new one): new slot sealed in the browser, code shown with "Done" (no re-typing), then a passkey assertion over a `recovery_rotate` ceremony and `PUT /v1/me/bundles/recovery`; one quiet line while no code exists (agent-core: `web/src/ui/settings/sections/passkeys/RecoveryCode.tsx`).
    The earlier deviation (new code only through `/recover`) is closed.
  - Source: agent-core: decisions/WEB-14.md #17; agent-core: decisions/KOR-01.md #12–#14; AUD-01 B-06; ADR-055
  - Handling: spec updated
- §: §3.2, §3.3 (registration, PRF required)
  - As built: No recovery-code step (unset recovery slot); a passkey without PRF output is refused at registration (the registration withdrawn with `DELETE /v1/me/registration`), when added and in a recovery (agent-core: `web/src/core/account/register.ts`, `web/src/ui/prf-missing/PrfRequired.tsx`, `src/agent_hub/auth/jobs.py`).
  - Source: ADR-055; agent-core: decisions/KOR-22.md
  - Handling: spec updated
- §: §3.3, §2.2 (device key storage)
  - As built: The device key lives in its own IndexedDB database `agent-platform-device` (store `keys`, per user), survives sign-out and is sealed as `b64u(nonce12 ‖ AES-GCM)` with the local-only AAD label `P ‖ "device-bundle\0" ‖ user_id`, not listed in 04 §3 (agent-core: `web/src/core/persist/device-key.ts:9,21`).
  - Source: agent-core: decisions/WEB-14.md #1; agent-core: decisions/WEB-14.md #2; agent-core: decisions/WEB-14.md #23
  - Handling: deviation
- §: §3.6 (remove passkey)
  - As built: "Remove" is not rendered for the only passkey (instead of disabled); removing the passkey of the current session warns and signs the browser out (agent-core: `web/src/ui/settings/sections/passkeys/PasskeyList.tsx:81`).
  - Source: agent-core: decisions/WEB-14.md #15
  - Handling: as built
- §: §4.1 (home)
  - As built: The home screen `/o/:org` always shows the composer (for users with `wg:write` somewhere) and the five newest tasks of the default workgroup (agent-core: `web/src/ui/screens/home/HomeScreen.tsx:61-66`).
  - Source: agent-core: decisions/WEB-04.md #14
  - Handling: as built
- §: §4.2 (title rules)
  - As built: Whitespace is Unicode `White_Space`; line breaks are CR LF, LF, CR, U+000B, U+000C, U+0085, U+2028, U+2029, cut literally; cases are pinned in `contracts/tasks/title.json` (agent-core: `contracts/tasks/title.json`).
  - Source: agent-core: decisions/WCR-01.md #8; agent-core: contracts/changes/WCR-01.md
  - Handling: as built
- §: §4.4 (elapsed time)
  - As built: Elapsed time is `received_at − created_at` of the session (a retry or follow-up creates a new session); the count is anchored on the `POST /v1/tasks` answer, else `estimatedAt`, else session creation (agent-core: `web/src/core/tasks/countdown.ts:116,127`).
  - Source: agent-core: decisions/WEB-04.md #6
  - Handling: as built
- §: §5.2 (subagent label)
  - As built: Session rows carry no label; subagents are labelled by their position in the session tree ("Subagent 1", "Subagent 1.2") (agent-core: `web/src/core/sessions/tree.ts:4,17`).
  - Source: agent-core: decisions/WEB-05.md #4
  - Handling: as built
- §: §6.1 (whiteboard list)
  - As built: Deleted entries stay listed as a muted row "This entry was deleted" with their history (agent-core: `web/src/ui/whiteboard/EntryItem.tsx:126`).
  - Source: agent-core: decisions/WEB-11.md #6
  - Handling: as built
- §: §7.4 (platform invitations)
  - As built: The list has the additional state "Passkey registered" (registered, not yet used); the `platform:inviter` right comes from the verified platform log, the page is a navigation entry of the category "Platform", hidden for everyone else (ADR-765) (agent-core: `web/src/core/platform/invites.ts:82`).
  - Source: agent-core: decisions/WEB-07.md #9
  - Handling: as built
- §: §9.1 (sessions)
  - As built: The sample contract has no task count; the session's task is shown (title, linked) (agent-core: `web/src/ui/screens/monitoring/MonitoringScreen.tsx:142-144`).
  - Source: agent-core: decisions/WEB-12.md #5
  - Handling: as built
- §: §9.1 (charts)
  - As built: Additional range 15 min; steps 15 s / 15 s / 60 s / 300 s / 1800 s / 7200 s / 21600 s; below 861 px an SVG drawing across the content width of the card, with its value range and its time range, replaces the uPlot chart (agent-core: `src/agent_hub/monitoring/read.py:126` `RANGES`, `web/src/ui/charts/Chart.tsx`, `web/src/ui/charts/Sparkline.tsx`; ADR-3670).
  - Source: agent-core: decisions/WEB-12.md #7; agent-core: decisions/WEB-12.md #8
  - Handling: as built
- §: §9.2 (audit time filter; also 03 §4.11)
  - As built: The hub applies the time window: `from`/`to` on `GET /v1/orgs/{org}/audit` and `GET /v1/me/audit`, in SQL, both inclusive to the millisecond (rule E-58, 2026-12-04; `src/agent_hub/audit/query.py` `parse_window`); the web client sends them and computes no filter of its own, the agent tool offers `audit --from/--to`.
    Until then the client filtered the loaded rows itself.
  - Source: decisions/HUB-16.md #15 and decisions/WEB-12.md #10 (change notes of 2026-12-04)
  - Handling: spec updated
- §: §10.1 (static serving)
  - As built: The hub also serves `GET /build-manifest.json` unchanged with `Cache-Control: no-cache` (404 without a build); source maps are emitted hidden (no `sourceMappingURL`) (agent-core: `src/agent_hub/static_routes.py:8,23`).
  - Source: agent-core: decisions/WEB-13.md #2; agent-core: decisions/WEB-01.md #7
  - Handling: as built
- §: §10.2 (SRI)
  - As built: SRI also covers code `rel="preload"`; the only exception is a data preload `<link rel="preload" href="/v1/config" as="fetch">` without integrity (allowed for `/v1/` paths only) (agent-core: `web/index.html:8`, `web/build/sri.ts:29-31`).
  - Source: agent-core: decisions/WEB-13.md #10; agent-core: decisions/WEB-01.md #22
  - Handling: as built
- §: §10.2 (M0 check)
  - As built: Verified in M0: xterm 5.5 with the WebGL/canvas addon loaded before `open()` and uPlot 1.6 inject no `<style>` and cause no CSP violation; no ADR-019 amendment is needed (agent-core: `web/e2e/probe/`).
  - Source: agent-core: decisions/WEB-01.md #19
  - Handling: as built
- §: §10.4 (config check)
  - As built: `origin` ≠ `location.origin` or `rp_id` ≠ host name → `origin_mismatch`; network error, non-JSON or missing fields → `unavailable`; the fetch uses `credentials: 'same-origin'` and the default cache (preload) (agent-core: `web/src/core/config/check.ts:55,66-68`).
  - Source: agent-core: decisions/WEB-01.md #13; agent-core: decisions/WEB-13.md #10
  - Handling: as built
- §: §10.4 (root key)
  - As built: Without `VITE_PLATFORM_ROOT_KEY` the public test root key is compiled in; `build --release` refuses the test key, a missing key and a dirty working tree; every build refuses a key that is not 32 bytes of canonical b64u (agent-core: `web/build/manifest.ts:13-19`).
  - Source: agent-core: decisions/WEB-01.md #12
  - Handling: as built
- §: §11 jobs 3 and 5 (`CK` for new devices)
  - As built: Wrapping the user's current `CK` for newly eligible devices is done by catch-up job 3 (`credWraps`, own `cred` slots from the hub's offer); job 5 does not wrap (agent-core: `web/src/core/jobs/credential-rewrap.ts:6-8`, `web/src/core/jobs/catch-up.ts:73`).
  - Source: agent-core: decisions/WEB-06.md #8; agent-core: decisions/WEB-10.md #12
  - Handling: as built
- §: §11 job 4 (rotations)
  - As built: The job does not read `rotation_pending`; owed rotations are derived from the verified log (`OrgState.pending`) and the verified platform log (decertified devices still assigned → `device_unassign` + R); at most 2 batches per run (agent-core: `web/src/core/jobs/rotation.ts:1-7,20`).
  - Source: agent-core: decisions/WEB-06.md #9; agent-core: decisions/WCR-02.md #15
  - Handling: as built
- §: §11 job 5 (also 04 §5.10)
  - As built: Loss of eligibility is derived by replaying the verified logs (5-minute skew margin, fail-closed); records authored by a device that lost eligibility are deleted instead of re-signed, and so are records under an epoch only a former agent of the user wrapped above the user's newest own epoch (ADR-082 section 9.15;
    only while the log of every org of the user is verified and not blocked, else the rotation waits); any other record the browser cannot open blocks the rotation (agent-core: `web/src/core/jobs/credential-rewrap.ts:46-55`, `web/src/core/credentials/rotation.ts:286-307`).
  - Source: agent-core: decisions/WEB-10.md #10; agent-core: decisions/WEB-10.md #11
  - Handling: as built
- §: §11 job 5 (epoch start; also 04 §5.10, 11 §8.4)
  - As built: Whether a loss of eligibility is older than the current `CK` epoch is decided against the hub's `created_at` of the user's own self-wrap, which nothing signs: a hub that dates the self-wrap after a loss makes the loss look handled and withholds a rotation the verified logs owe (as it can by refusing `POST /v1/me/credentials/rotate`);
    it cannot make a new key reach a device the logs do not entitle.
    The web client and the agent tool share this (agent-core: `web/src/core/jobs/credential-rewrap.ts`; agent: `src/agent_platform/credkey.py`).
    Within the 5-minute margin of that start the agent tool also reads `cred_holders` of `GET /v1/me`: a loss of a device that holds no wrap of the newest epoch is settled (ADR-5858); a hub that leaves a device out withholds a rotation in the same way.
  - Source: agent: decisions/KOR-42.md
  - Handling: deviation
- §: §12.1 (layout)
  - As built: From `md` to `lg` an icon rail at the left (until 2026-12-12 a navigation row under the header, which wrapped into two lines); from `lg` a left sidebar with navigation and the readable workgroups of the active org; the org list stays in the header switcher; the bottom bar appears only with an active org (agent-core: `web/src/ui/shell/Nav.tsx:30-33`).
  - Source: agent-core: decisions/WEB-13.md #3
  - Handling: as built
- §: §12.1 (terminal on phones)
  - As built: Pinch-zoom cannot be limited to the terminal with CSS: it stays allowed on all pages (WCAG 1.4.4) and the terminal scrolls horizontally at fixed geometry (agent-core: `web/index.html:5`).
  - Source: agent-core: decisions/WEB-13.md #6
  - Handling: deviation
- §: §12.1 (touch targets)
  - As built: Touch targets ≥ 44 × 44 px, with inline links inside Markdown text excepted (WCAG 2.5.8).
  - Source: agent-core: decisions/WEB-13.md #9
  - Handling: as built
- §: §12.2 (code splitting)
  - As built: Terminal, charts, Markdown and the security page load lazily; settings stay in the start chunk (coverage merge); lazy chunks carry SRI since KOR-04;
    the start budget of 300 KiB is checked by `build:check` (agent-core: `web/src/ui/charts/Chart.tsx:12`, `web/src/ui/screens/session/SessionScreen.tsx:22`, `web/src/ui/screens/security/routes.tsx:8`, `web/src/ui/screens/settings/routes.tsx:3-5`, `web/build/budget.ts:10`).
  - Source: agent-core: decisions/WEB-13.md #10; agent-core: decisions/ACC-FINAL.md #9
  - Handling: deviation
- §: §12.6 (unsupported browser)
  - As built: A browser whose IndexedDB cannot be opened also gets the unsupported page (agent-core: `web/src/ui/shell/support.ts:2`).
  - Source: agent-core: decisions/WEB-03.md #15
  - Handling: as built
- §: §13 (also 07 §3 `web/src/**`)
  - As built: `src/core/**` is gated by Vitest alone and left out of the merge; the rest of `src` is 100 % merged from Vitest and Playwright (unminified E2E build), except that the branches of `src/ui/**` count from Vitest alone (decision WEB-03 18d); the "missing data" check still covers every file (agent-core: `web/e2e/fixtures/coverage-options.ts:49` and `:57`).
  - Source: agent-core: decisions/WEB-03.md #18; agent-core: decisions/WEB-01.md #6
  - Handling: as built

## 07 Testing

- §: §3 (exclusions)
  - As built: Test infrastructure outside the coverage gate is named with its reason: probe drivers `scripts/probes/probe_*.py`, `probehost.py`, `tui_guest.py` (agent), `scripts/hub_test_*.py`, Playwright fixtures and helpers, `web/scripts/*.mjs` (agent-core).
  - Source: agent: decisions/PRB-01.md #2; AUD-01 B-31 (CM-03, D2-06)
  - Handling: spec updated
- §: §2.1 (audit chain)
  - As built: "Hub audit chain verifies" is checked with the operator command `agent-hub audit verify`, which verifies chain and newest checkpoint offline and prints the API's JSON (exit 0 ok, 1 broken, 2 configuration, 3 database unreachable) (agent-core: `src/agent_hub/audit/cli.py:59-63`).
  - Source: agent-core: decisions/ACC-M1.md #1; agent: decisions/ACC-M1.md #1
  - Handling: as built
- §: §2.1, §5.2 (doubles on loopback)
  - As built: The guest reaches the model double on its own loopback through a reverse SSH tunnel per VM (`ssh -N -R 127.0.0.1:<port>:127.0.0.1:<port>`), the upstream stays `http://127.0.0.1:<port>`;
    the egress check allows the guest OS's NTP and DNS to the device's own resolvers through the Lima host agent (agent-core: `e2e/platform/orchestrator/tunnels.py`, `e2e/platform/orchestrator/egress.py`).
  - Source: ADR-034
  - Handling: as built
- §: §3 (coverage sources)
  - As built: `source` also includes `scripts/probes/probelib` and `deploy/monitoring/agent_monitoring` (agent: `.coveragerc-platform:8-9`).
  - Source: agent: decisions/PRB-01.md #2; agent: decisions/MON-01.md #10
  - Handling: spec updated
- §: §3, §8 (`platform-hub`)
  - As built: The job runs `make platform-lint platform-types platform-test platform-contracts`; `make platform-test` runs pytest with pytest-xdist workers (`PLATFORM_TEST_WORKERS`, default 4) and pytest-cov under the same `[tool.coverage]` configuration (agent-core: `Makefile:10,35`, `.github/workflows/platform-hub.yml:47`).
  - Source: agent-core: decisions/INF-01.md #3
  - Handling: as built
- §: §4 (`VERSION`)
  - As built: `VERSION` is the SHA-256 over the lines `<sha256>  <relpath>\n` of every file except a root-level `VERSION`, sorted by POSIX path, skipping `node_modules`, `__pycache__`, `.pytest_cache`, `.DS_Store` (agent-core: `scripts/contracts_version.py:17-39`).
    Since 2026-12-01 it is computed when needed and never committed; `tests/platform/test_derived_files.py` fails while `contracts/VERSION` exists.
  - Source: agent: decisions/FND-00.md #11
  - Handling: as built
- §: §5.1, §5.2 (egress proxy)
  - As built: There is no proxy process: the proxy variables point at a closed loopback port (9) and `NO_PROXY` lists loopback names; egress is logged through relays for every hub and double link plus a fail-closed connection sampler (`ps`/`lsof` every 0.5 s) (agent-core: `e2e/platform/orchestrator/egress.py:5-16`, `e2e/platform/orchestrator/config.py:9,179`).
  - Source: agent-core: decisions/SCN-00.md #3; agent-core: decisions/SCN-00.md #20; agent-core: decisions/SCN-00.md #27; agent-core: decisions/SCN-00.md #28
  - Handling: deviation
- §: §5.1, §5.2, §9 (fake clocks)
  - As built: The hub has no test clock; `POST /clock/advance` answers `501 not_available`; expiry tests use short real expiries (e.g. a 5 s invitation) and the hub's expiry job (agent-core: `e2e/platform/orchestrator/routes/clock.py:16`).
  - Source: agent-core: decisions/SCN-03.md #1
  - Handling: deviation
- §: §5.2 (golden image)
  - As built: The golden cannot be built inside the hermetic run: a shared cache `cache-golden-<sha12>` is built beforehand and adopted by the runner with `agent-runner image adopt` (TEST_MODE only); a run that would have to build fails (agent-core: `e2e/platform/orchestrator/run.py:393`).
  - Source: agent-core: decisions/SCN-01.md #2; agent-core: decisions/SCN-01.md #17; agent-core: decisions/ACC-M1.md #5; agent-core: decisions/SCN-06.md #11
  - Handling: deviation
- §: §5.2 (stability run)
  - As built: The stability run is `run.sh --repeat N`: N complete runs with fresh services, stopping at the first red one (agent-core: `e2e/platform/run.sh:3`).
  - Source: agent-core: decisions/SCN-00.md #6
  - Handling: as built
- §: §5.2 (test images)
  - As built: E2E and ATK runs use TEST_MODE goldens (shared cache built with `image build --tag <sha12> --test-model-port 9`, `AGENT_RUNNER_TEST_MODE=1`); they keep their own sudo grant for the Lima default user for the orchestrator's test hooks (the image's own rule gives that user root only with `guest_operator_root` true, ADR-465 section 6 and its addendum;
    the TEST_MODE grant is independent of it) (agent-core: `e2e/platform/orchestrator/golden.py:7-8,32,105`).
  - Source: ADR-036
  - Handling: deviation
- §: §7 (ATK execution)
  - As built: ATK runs separately via `scripts/run-atk.sh` (pytest marker `atk`, only with `AGENT_ATK_RUN=1`, own TEST_MODE golden), not via `e2e/platform/run.sh --topology t1` (agent: `scripts/run-atk.sh`; agent-core: `e2e/platform/run.sh`).
  - Source: agent: decisions/ATS-01.md #2
  - Handling: as built
- §: §8 (`platform-guest-linux.yml`)
  - As built: The `combine` job lives in `platform-runner.yml`, which calls `platform-guest-linux.yml` as a reusable workflow (`workflow_call`/`workflow_dispatch` only, no own push/PR trigger), merges all coverage data and enforces 100 % (agent: `.github/workflows/platform-runner.yml:64-79`, `.github/workflows/platform-guest-linux.yml:8-9`).
  - Source: agent: decisions/FND-00.md #16; agent-core: decisions/FND-00.md #16
  - Handling: as built
- §: §9 (model double)
  - As built: `GET /v1/models` is deliberately not served; bodies over 64 MiB get 413, requests without `content-length` 411, and a wildcard bind is refused (agent: `src/agent_doubles/model`).
  - Source: agent: decisions/DBL-01.md #4; agent: decisions/DBL-01.md #6
  - Handling: deviation
- §: §3.1 (volume gate projects), ADR-086 §4 (order of the volume projects), §1 (phone projects of device specs after `devices`)
  - As built: No project depends on another: every project runs in the first phase, except the three time-to-interactive projects (`performance*`, 06-web.md §12.2), which depend on every other project and run last, in a phase of their own (HOT-21 amendment 2026-12-08); the projects that must not share a hub in lanes of their own (hub test server, database, device double, port pair;
    `web/e2e/fixtures/env.ts`), `volume` and `volume-mobile` at the same time and beside the rest of the suite; the time budgets keep their calibrated slowdown.
    The data set of a volume lane comes from a cache per schema and generator state (`scripts/hub_test_volume_cache.py`); the volume founder holds the community key in those lanes (agent: `web/playwright.config.ts`, `scripts/hub_test_volume.py`).
  - Source: agent: decisions/HOT-21.md
  - Handling: deviation

## 08 Monitoring

- §: §3 (operator subscriptions)
  - As built until 2026-12-27: three textfile gauges of the operator's token files (`agent_runner_operator_subscription_files{state}`, `_sessions{file}`, `_newest_change_age_seconds`).
    They ended with the token files (ADR-538 section 5a); no contract ever held them.
  - Source: agent: decisions/KOR-23.md #6; ADR-052
  - Handling: spec updated
- §: §3 (`vm_slots`)
  - As built: The gauge is exported as `agent_runner_device_vm_slots` (no `_total` suffix on gauges, promtool lint) (agent: `src/agent_runner/metrics/textfile.py:13,128`, `deploy/monitoring/README.md:24`).
    The gauge left with `contracts/changes/VM-SLOTS.md`.
  - Source: agent: decisions/RUN-15.md #12; ADR-042
  - Handling: as built
- §: §3 (`model_spend_usd`)
  - As built: `agent_runner_device_model_spend_usd` has the windows `daily`, `weekly`, `monthly`, `total`; the value is absent before the first read and when the last successful read is older than 45 min (agent: `src/agent_runner/quota/openrouter.py:29`, `src/agent_runner/metrics/sampler.py:172`).
  - Source: agent: decisions/RUN-12.md #18; agent: decisions/RUN-15.md #20
  - Handling: as built
- §: §3, §5 (`TEXTFILE_DIR`)
  - As built: The runner writes into its own `TEXTFILE_DIR`; the install step creates one root-owned symlink `<node_exporter textfile dir>/agent_runner.prom` → `<TEXTFILE_DIR>/agent_runner.prom`; the runner user gets no write access to the node_exporter directory (agent: `deploy/monitoring/textfile-dir.md:11,22`).
  - Source: agent: decisions/MON-01.md #2
  - Handling: as built
- §: §5 (alert rules)
  - As built: Severity `critical` for textfile-absent, sync-fatal and hub-disconnected; `warning` for textfile-stale, capacity-low, vm-probe-failed and session-oom (agent: `deploy/monitoring/alerting/agent-platform.yaml`).
  - Source: agent: decisions/MON-01.md #5
  - Handling: as built
- §: §1.2 (a device view names each value with its source), 06-web.md §7.3 and §7.6
  - As built: When the host's `vm_stat` reading fails, the runner still sends `memory_measured_free_mib`, then derived from the memory promised to VMs and what idle work VMs give back, not measured (agent: `src/agent_runner/vm/capacity.py:217-235`, `vm/lifecycle.py:443`).
    The heartbeat carries no flag for this case, so the device card and the region "Room for VMs" of the page of one device label the figure measured (agent: `web/src/ui/screens/devices/Capacity.tsx`, `web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx`).
  - Source: Review 1 and Review 2 of agent pull request #1533
  - Handling: open defect

## ADRs

- §: ADR-027 §4 (runner and hub registration points)
  - As built: Further discovered points: runner `<area>/shutdown.py:HOOKS` (awaited on SIGTERM before tasks are cancelled), `<area>/uninstall.py:CLEANERS` (run by `agent-runner uninstall`), `connect.py:HOOKS`, `heartbeat.py:SECTIONS` (ADR-028), `consumers.py:CONSUMERS` (ADR-039), `session_prompt.py:FIRST_PROMPT`, `session_state.py:OBSERVERS` (ADR-032), `session_request.py:AMENDERS` (ADR-033),
    `query_tools.py:TOOLS`, `subagent_finished.py:NOTIFY` (ADR-038), `op_prechecks.py:PRECHECKS`, `op_finished.py:NOTIFY` (ADR-041); hub `outbox.py:BASE_KINDS` (ADR-037) and `budget.py:CHECK` (ADR-031) (agent: `src/agent_runner/registry.py:10,16,121-131`, `src/agent_runner/sync/extensions.py:59,72`; agent-core: `src/agent_hub/outbox/chains.py:25`, `src/agent_hub/usage/budget.py`).
  - Source: agent: decisions/RUN-01.md #18; ADR-028; ADR-031; ADR-032; ADR-033; ADR-037; ADR-038; ADR-039; ADR-041
  - Handling: spec updated
- §: ADR-027 §4 (guest registration points)
  - As built: Guest `control_routes` modules may also export `API_OPS` (api.sock ops), `SESSION_EVENTS` (sandbox_ready/agent_starting/agent_ended callbacks), `CONTROL_ACTIONS` (control actions other than stop) and `SUBAGENT_STOP` (callbacks after a subagent's Stop), with the same discovery rule (agent:
    `src/agent_guest/registry.py:9`, `src/agent_guest/sessions.py:43-46,767-780`, `src/agent_guest/control_routes/control.py:20,116-121`).
  - Source: agent: decisions/GST-01.md #3; agent: decisions/GST-02.md #23; agent: decisions/GST-02.md #24; agent: decisions/GST-02.md #30; agent: decisions/GST-06.md #15
  - Handling: spec updated
- §: ADR-038 (finished ping ID)
  - As built: A UUIDv5 would violate `common.json#/$defs/uuid` (v7); both runner pings use `stable_ping_id(kind, ref)`: UUIDv7-shaped, timestamp bits from `ref`, the rest from SHA-256 over `kind:ref` (agent: `src/agent_runner/pings/send.py:49`).
  - Source: agent: decisions/RUN-14.md #4
  - Handling: as built

## Unverified

ACC-FINAL checked every bullet against the code (`docs/platform/acceptance/FINAL.md`, section "Register"); bullets settled in the code or the specification were removed (IOAccounting, quota polling, `invite.use`, `user_invite`, read-log placement, the two specification cross-reference errors), the result is appended to each remaining one.

- `Agent-Hub-Key` is only format-checked, not compared (the device file stores no hub key ID); 03 §1 only requires verification against the pinned key, so probably no deviation (agent: decisions/RUN-02.md #3).
  ACC-FINAL: no deviation (the signature is verified against the pinned hub key).
- The runner does not report delivered prompt IDs to the hub; 03 §6.1 does not say where `delivered_prompt_event_ids` comes from (covered by ADR-033); the hub side was not checked in code (agent: decisions/RUN-05.md #14; agent-core: decisions/HUB-09.md).
  ACC-FINAL: no deviation (the hub derives the IDs from `working` transitions and `session.prompt_refused`).
- ATK package texts cite `tests/platform/atk/evidence.py`, `make platform-atk` and a `-k` selection that are not in spec 10; probably irrelevant (agent: decisions/ATS-01.md #1, #2; agent: decisions/ATS-02.md #18).
  ACC-FINAL: no deviation (package texts only).
- The ATK scenario files lie flat as `scenarios/atk-NN.json`, not under `scenarios/atk/README.md` as a package text says; unclear whether 07 §2.3 conflicts (agent: decisions/DBL-01.md #1).
  ACC-FINAL: no deviation.
- E2E quota polls (`/api/v1/key`, `/api/oauth/usage`) are served by `e2e/platform/orchestrator/usage_double.py` (agent-core), which 07 §9 does not list (agent: decisions/DBL-01.md #20).
  ACC-FINAL: deviation, test infrastructure only.
- `make platform-test` runs with pytest-xdist (`-n 4`) and there is a new target `platform-ci-concurrent`; pytest-timeout 180 s and faulthandler are used; 07 names no test limits; not counted as deviations (agent: decisions/INF-01.md; agent-core: decisions/FIX-01.md).
  ACC-FINAL: no deviation.
- 05 §5.5 "`StopFailure` → `session.status` with error": the guest journals only `session.hook`; not checked whether the runner derives `session.status` from it (agent: decisions/GST-06.md #14).
  ACC-FINAL: deviation, low: a main session goes `idle` without a `session.status` error; the error shows only in the transcript output.
- 05 §6.1 step 6: both the first pane/transcript output and the visible input box set `prompt_delivering`; which mechanism is authoritative is open (agent: decisions/GST-05.md #8; agent: decisions/GST-06.md #9).
  ACC-FINAL: no deviation (both signals move only from `agent_starting`; the first wins).
- `suspended` sessions do not prevent the idle stop but protect against the LRU stop; 05 §3.5 leaves this open (agent: decisions/VM-02.md #13).
  ACC-FINAL: no deviation.
- The session token stays in `cidata.iso` until the next start, while 05 §3.2 says "removed from the instance config after first use"; open whether this needs a note (agent: decisions/VM-02.md #1).
  ACC-FINAL: deviation, low (instance directory 0700 of the runner account, which holds the token anyway).
- The probe budget definitions (2 s budget from `tui_start`, end-to-end without hub) were not compared with 05 §6.1/§10 (agent: decisions/PRB-01.md #7).
  ACC-FINAL: no deviation.
- 08 §7 "scrape of the runner device" vs. the test stack, where node_exporter and Prometheus run in the VM; possibly only loose wording (agent: decisions/MON-01.md #11).
  ACC-FINAL: no deviation (loose wording).
- Only `subagent.request` queries the budget (ADR-031); 03 §8.3 H4 is phrased generally; probably sufficient (ADR-031).
  ACC-FINAL: no deviation.
- The hub does not check the platform budget on `POST /v1/tasks` or follow-ups; the runner fails the session with `budget_exceeded`; not checked whether 05 §6.1/§10 describe this (agent-core: decisions/HUB-14.md #10).
  ACC-FINAL: no deviation (the session fails with `budget_exceeded`).
- `vm_state` columns `memory_mib`, `disk_gib` are `integer` (2^31−1) while the contract allows 2^53−1; contract vs. code (agent-core: decisions/HUB-10.md #10).
  ACC-FINAL: deviation, harmless (larger values are refused by validation).
- 04 §4.3 `ref`: the specification says "object id", the contract has `uuid_or_empty`, the Python reference accepts `[A-Za-z0-9._:/-]{1,200}`; open whether the reference narrows or the specification widens (agent-core: decisions/CRY-01.md #6; agent-core: decisions/SCN-04.md #13).
  ACC-FINAL: deviation, harmless (the references accept more than the contract).
- Unsigned refusals for browser session keys are accepted deliberately; open whether to record them as a deviation instead of a refinement (agent-core: decisions/SCN-03.md #24).
  ACC-FINAL: deviation, low: refusals raised before the signature check go out unsigned; impact at most a forged refusal.
- `POST /v1/sessions` `model.env` is closed to the model variables of 05 §10.3 with units for `limits`; not recorded since the schema is authoritative (agent-core: decisions/CTR-02.md #6).
  ACC-FINAL: no deviation.
- Client-side 04 §8 codes (`prf_length`, `recovery_code_length`, …) carry `origin: hub` and status 400 in the contract although only clients produce them (agent-core: decisions/CTR-01.md #24).
  ACC-FINAL: deviation, harmless (contract metadata).
- A platform invitation with `lookup.registered: true` ends in `invite_registered` (no continuation, release after 24 h); 06 §3.1 names `invite_registered` only in state `existing_account` (agent-core: decisions/WEB-03.md #8).
  ACC-FINAL: no deviation (spec gap; an interrupted platform registration waits for the 24 h release).
- Forms offer only workgroups whose current key the admin holds (else `epoch_stale`); 06 §7.1 and §7.3 do not name this restriction (agent-core: decisions/WEB-06.md #5, #6; agent-core: decisions/WEB-07.md #6).
  ACC-FINAL: no deviation (cryptographically necessary).
- The device list is polled every 15 s (no presence frame in 03 §5); 06 §7.3 says "appears live"; probably sufficient (agent-core: decisions/WEB-07.md #4).
  ACC-FINAL: no deviation (enrolments appear on every verified-log change; the poll is for presence).
- `notification` frames arrive only on the one stream of the browser, so toasts appear only for its org; 06 §6.2 is silent (agent-core: decisions/WEB-11.md #12).
  ACC-FINAL: no deviation (one stream at a time, of the active org or, while the page "Orchestrator" shows its task, of the private org, ADR-763 §3a; other orgs reach the badge at the next `GET /v1/me`).
- Client-side codes `request_failed`, `timeout` (for `expired`), `settings_conflict` and `ui_error` are not checked against the error catalog or 03 §11 (agent-core: decisions/WEB-09.md #3, #9; agent-core: decisions/WEB-01.md #14).
  ACC-FINAL: no deviation (these codes never cross the API).
