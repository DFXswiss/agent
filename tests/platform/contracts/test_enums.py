"""CON-01/CON-03: the closed lists of `contracts/enums/` equal the specification. Each table below quotes its source;
the enums and the enumerations inside the schemas must agree with them."""

from __future__ import annotations

import itertools
import re
from typing import Any

import pytest

from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

ENUMS = CONTRACTS / "enums"


def enum_file(name: str) -> dict[str, Any]:
    document: dict[str, Any] = load_json(ENUMS / name)
    return document


# 03-api.md section 11 (status per code) and 04-crypto.md section 8 ("status 400 unless listed above").
SPEC_ERRORS: dict[int, str] = {
    400: "request_invalid header_invalid params_invalid non_ascii kind_not_allowed epoch_stale invite_code_invalid"
    " ceremony_invalid client_data_invalid challenge_mismatch origin_mismatch attestation_invalid"
    " authenticator_data_invalid rp_id_mismatch user_presence_missing user_verification_missing credential_invalid"
    " statement_invalid certificate_expiry_invalid counter_regressed"
    # 04-crypto.md section 8 codes not listed in 03-api.md section 11
    " decrypt_failed prf_length recovery_code_length hpke_short invite_code_length wrap_unauthorized log_empty"
    " log_chain log_genesis log_accept log_signature log_rights log_epoch log_type invite_not_in_log invite_consumed"
    " invite_revoked author_not_writer"
    # ADR-060 (KOR-37)
    " account_code_invalid log_admit"
    # ADR-082 (KOR-57)
    " log_agent"
    # 11-agent-access.md section 4 (KOR-42, ADR-067)
    " handover_required handover_unexpected"
    # 13-work-vm.md section 2 (contracts/changes/VM-PACKAGES.md): a size that is no number of packages 1 to 12
    " vm_size_invalid",
    401: "signature_missing key_unknown key_revoked time_skew signature_invalid nonce_replayed session_expired"
    " unauthorized"
    # 11-agent-access.md section 4 (KOR-24)
    " claim_invalid",
    403: "forbidden last_admin last_passkey device_not_assigned platform_invite_required platform_access_denied"
    " pairing_gesture_required placement_forbidden"
    # 14-community.md section 4.1 (KOR-26)
    " community_muted"
    # ADR-078 (contracts/changes/KOR-47.md)
    " identity_forbidden"
    # ADR-098 (contracts/changes/KOR-75.md): a session's agent cannot switch a mode on without an instruction
    " mode_needs_instruction"
    # ADR-1417 (contracts/changes/COORDINATOR-STAYS-ON.md): a session never switches the coordinator off while its task
    # has an open pull request
    " mode_stays_on"
    # ADR-1750 section 5 (contracts/changes/STEP-CONFIRMATION.md): a step of the person without its confirmation
    " confirmation_required",
    404: "not_found invite_unknown pairing_unknown identity_unproven",
    409: "id_conflict event_conflict seq_conflict version_conflict origin_seq_gap origin_seq_conflict no_device"
    " already_assigned rotation_required no_device_available invite_registered peer_outdated"
    # ADR-082 (KOR-57)
    " client_outdated agent_batches_incomplete agent_gen_mismatch orchestrator_unavailable"
    # 14-community.md section 4.1 (KOR-26)
    " community_not_member community_epoch_exists community_no_key placement_invalid"
    # 13-work-vm.md section 13.6 (contracts/changes/KOR-44.md): no valid watch lease for live frames
    " not_watched"
    # ADR-081 section 8 (contracts/changes/HOT-39.md): the uploaded login is an organization's subscription already
    " subscription_duplicate_account"
    # ADR-098 (contracts/changes/KOR-75.md): a mode whose needs are off
    " mode_needs"
    # ADR-455 section 4 (contracts/changes/TICKETS.md): the same link of two tasks under another ID
    " conflict"
    # ADR-1027 (contracts/changes/ADR-1027.md): a model outside the combination a task is pinned to
    " combination_fixed"
    # ADR-1027 section 8: a combination of another program named while the switch `multi_agent` is off
    " combination_unavailable"
    # ADR-820 (contracts/changes/ADR-820-DECISIONS.md): a decision that runners below version 19 would ignore
    " decision_ignored",
    410: "invite_expired",
    413: "quota_exceeded",  # KOR-33 (ADR-072 section 6): a context checkpoint over its quota
    429: "rate_limited",
    503: "unavailable"
    # contracts/changes/HEALTH-BACKUP.md: the daily backup of the hub database is failed, stale or unknown
    " backup_unhealthy",
}
SPEC_SIZE_EXCEEDED = [400, 413]  # listed under 400 and 413 in 03-api.md section 11
SPEC_CLIENT_ONLY = (
    "login_automation_failed prf_missing log_rollback log_fork platform_root_mismatch pairing_mismatch"
    " decision_missing"  # ADR-820, WP-00 (contracts/changes/ADR-820-DECISIONS.md)
)
# 04-crypto.md section 8, complete (every code must be in error-codes.json).
SPEC_CRYPTO = (
    "non_ascii header_invalid signature_invalid decrypt_failed prf_length prf_missing recovery_code_length hpke_short"
    " invite_code_length invite_code_invalid event_conflict epoch_stale kind_not_allowed size_exceeded"
    " wrap_unauthorized platform_root_mismatch account_code_invalid seq_conflict log_empty log_chain log_genesis"
    " log_accept log_admit log_agent log_signature"
    " log_rights log_epoch log_type log_rollback log_fork invite_not_in_log invite_consumed invite_expired"
    " invite_revoked author_not_writer last_admin rotation_required"
)
# 03-api.md section 11.
SPEC_OPERATION_ERRORS = (
    "unknown_type params_invalid repo_not_allowed repo_not_accessible branch_protected branch_exists non_fast_forward"
    " path_invalid secret_detected size_exceeded github_not_connected not_found limit_exceeded budget_exceeded"
    " credit_exhausted"  # 12-billing.md section 6 (contracts/changes/KOR-31.md)
    " rights_denied hub_unreachable upstream_error timeout model_not_allowed"
    " combination_unavailable"  # ADR-1027 section 13: a subagent of a task pinned to a further program
    " tree_mismatch no_changes"
    " workvm_unavailable"  # 13-work-vm.md section 2 (contracts/changes/KOR-29.md)
    " identity_forbidden identity_unavailable"  # ADR-078 (contracts/changes/KOR-47.md)
    " conflict_markers conflicts_unresolved merge_outdated merge_pending merge_unsupported"
    " workspace_dirty"  # ADR-084 (contracts/changes/KOR-48.md)
    " device_failed"  # ADR-087 section 4 (contracts/changes/KOR-58.md)
    " repo_read_only"  # HOT-33 (contracts/changes/HOT-33.md)
    " mode_not_instructed mode_needs"  # ADR-098 section 3 (contracts/changes/KOR-75.md)
    " device_short"  # ADR-631 section 6 (contracts/changes/ADR-631.md)
    " host_offline"  # ADR-904 section 4, stage S4a (contracts/changes/ADR-904.md)
    " label_forbidden"  # ADR-983 (contracts/changes/ADR-983.md)
    " review_duplicate"  # ADR-1145 (contracts/changes/ADR-1145.md)
    " vm_size_invalid"  # 13-work-vm.md section 2 (contracts/changes/VM-PACKAGES.md)
    " merge_release_base"  # ADR-695 addendum of 2026-12-14 (contracts/changes/MERGE-RELEASE-BASE.md)
    " runner_outdated"  # the hub's compatibility window (contracts/changes/RUNNER-OUTDATED.md)
    " params_lost"  # ADR-538 section 4b point 1, the hand-over of a registration (contracts/changes/ADR-538.md)
    " question_needs_reason"  # ADR-2194, the question rule (contracts/changes/QUESTION-RULE.md)
)
SPEC_SESSION_FAILURES = (
    "model_access_unavailable vm_start_failed guest_unreachable sandbox_failed agent_start_failed agent_exited"
    " prompt_refused delivery_failed device_offline device_shutdown capacity_exhausted runtime_exceeded budget_exceeded"
    " credit_exhausted"  # 12-billing.md section 7 (contracts/changes/KOR-31.md)
    " oom unassigned"
    # KOR-40, ADR-064 section 2: the guest ended the session because a decision hook failed
    " hook_unavailable"
    # ADR-081 section 3 (contracts/changes/KOR-50.md): no allowed model access is left for a subagent session
    " model_quota_exhausted"
    # ADR-087 section 3 (contracts/changes/KOR-58.md): the hub moved the session off a failed device
    " device_failed"
    # 05-runner.md section 3.3 (contracts/changes/HOT-34.md): the workgroup's VM was set aside, no replacement made
    " vm_set_aside"
    # ADR-371 (contracts/changes/HOT-51.md): the hub's watchdog ended the session in a transitional state
    " stalled"
    # ADR-308 second revision (contracts/changes/E-47-setup.md): no call of a local session's starter's agent
    " local_unreachable"
    # ADR-484 (contracts/changes/ADR-484.md): a local session still live when the local session was removed
    " local_session_removed"
    # ADR-631 section 3 (contracts/changes/ADR-631.md): the device released the session so that its task moves
    " device_short"
    # ADR-433 section 5 (contracts/changes/ORG-SKILLS.md): the organization's skill set could not be used
    " skills_unavailable"
    # ADR-791 section 5 (contracts/changes/ADR-791.md): the session was served across provider families
    " model_not_allowed"
    # ADR-818 section 7 (contracts/changes/ADR-818.md): a runner that obeys the access orders got none for the session
    " access_order_missing"
    # ADR-064 section 1a (contracts/changes/CONTEXT-OVERFLOW.md): the conversation no longer fit, even after compaction
    " context_overflow"
    # ADR-641 section 2 as amended (contracts/changes/TASK-MODEL-PLACEMENT.md): a start queued on a device without
    # `task.model` ended by the hub when the task's model was chosen
    " model_outdated"
    # ADR-1027 (contracts/changes/ADR-1027.md): the task's pinned combination cannot run, nothing falls back
    " combination_unavailable"
    # contracts/changes/RUNNER-NOT-UPDATED.md: a resting session moved off an online device whose runner stayed below
    # the minimum runner version after a release longer than the hub's grace
    " runner_not_updated"
)
# 03-api.md section 6.1 / 02-data-model.md section 4.
SPEC_OUTBOX_KINDS = (
    "event session_transition vm_state operation_transition usage quota metrics audit wrap"
    " runtime"  # 12-billing.md section 4 (contracts/changes/KOR-31.md)
    " operator_quota dfx_key_state dfx_key_issued dfx_key_usage session_wait"  # ADR-081 (contracts/changes/KOR-50.md)
    " session_release"  # ADR-631 sections 3 and 6 (contracts/changes/ADR-631.md)
    " child_prompt"  # ADR-631 section 7 (contracts/changes/ADR-631.md)
    " access_observation"  # ADR-818 section 6 (contracts/changes/ADR-818.md)
    " access_refused"  # ADR-818 section 5 (contracts/changes/ADR-818.md)
    " job_memory"  # 08-monitoring.md section 4.1 (contracts/changes/JOB-TIMELINE.md)
    " orchestrator_claim"  # ADR-320 section 4, 05-runner.md section 17.7
    " relay_key"  # ADR-538 section 3a (contracts/changes/ADR-538-P3-relay.md)
    " central_channel"  # ADR-538 section 4b point 3 (contracts/changes/ADR-538.md, step P4 part 2b)
    " run_usage"  # ADR-2970 (contracts/changes/ADR-2970.md)
)
SPEC_OUTBOX_AUDIT = (
    "hook.denied read.session.<tool> ping.delivered session.prompt_refused session.prompt_withdrawn"
    " model.provider_outside_allowlist runner.inbound_rejected runner.log_rollback runner.log_fork runner.alert"
    " session.context_restored session.context_fallback"
    " runner.operator_github_users"  # ADR-078 section 7 (contracts/changes/KOR-47.md)
    " session.model_switched"  # ADR-081 section 5 (contracts/changes/KOR-50.md)
    " mail.read"  # ADR-099 section 7 (contracts/changes/KOR-74.md)
    " dfx.read"  # ADR-110 section 6 (contracts/changes/DBG-01.md)
    " session.continued"  # ADR-070 addendum HOT-28 (contracts/changes/HOT-28.md)
    " ci.job"  # spec 16 section 18.1 (contracts/changes/CI-01.md)
    " session.pr_missing"  # the draft pull request before the code (contracts/changes/DRAFT-PR.md)
    " runner.task_wiped"  # ADR-776: a closed task wiped from a runner device (contracts/changes/ADR-776.md)
    " cloudflare.pages"  # ADR-524 section 6 (contracts/changes/CFP-01.md)
    " session.skills"  # ADR-433 section 5 (contracts/changes/ORG-SKILLS.md)
    " vault.web_request"  # ADR-904 stage S1b (contracts/changes/ADR-904.md)
    " session.context_fact"  # ADR-064 section 1a (contracts/changes/CONTEXT-OVERFLOW.md)
    " session.target_moved"  # ADR-1316 P9b decision D-5 (contracts/changes/ADR-1316-P9b.md)
    " session.stopped_early"  # #2194, the early-stop check (contracts/changes/EARLY-STOP.md)
    " session.turn_checked"  # ADR-4681 section 7 (contracts/changes/ADR-4681-session-rest.md)
    " session.rest"  # ADR-4681 section 8 (contracts/changes/ADR-4681-session-rest.md)
    " vault.ssh"  # ADR-904 stage S1d (contracts/changes/ADR-904.md)
    " vault.telegram"  # ADR-904 stage S2b (contracts/changes/ADR-904.md)
    " mail.write"  # ADR-904 stage S2a (contracts/changes/ADR-904.md)
    " read.session.read_skill"  # ADR-433 section 4 (contracts/changes/ADR-433-on-demand.md)
)
# 03-api.md section 8.1: the session platform tools that read (request_operation writes); get_reference returns text
# of the image only, so it has no audit row (ADR-2944).
SPEC_MCP_TOOLS = (
    "get_context list_workgroups list_members list_tasks get_task get_task_messages get_whiteboard get_notifications"
    " request_operation get_operation list_operations"
    " get_usage list_audit list_workgroup_operations get_metrics"  # ADR-097 section 3 (contracts/changes/KOR-53.md)
    " get_subagent_result"
    " read_skill"  # ADR-433 section 4 (contracts/changes/ADR-433-on-demand.md)
)
# 02-data-model.md section 2.9 (patterns expanded by the sources named in audit-actions.json).
SPEC_AUDIT_FIXED = (
    "auth.register auth.login auth.recovery auth.passkey_add auth.passkey_remove auth.session_end auth.refused"
    " event.append task.create task.close session.control credential.put credential.delete device.enroll"
    " device.certify device.connect device.disconnect whiteboard.notify ping.delivered hook.denied"
    " session.prompt_refused model.provider_outside_allowlist runner.inbound_rejected runner.log_rollback"
    " runner.log_fork runner.alert session.context_restored session.context_fallback session.context_saved"
    " session.context_refused session.pr_linked"
    # ADR-083 (KOR-46): withdrawing a waiting prompt
    " prompt.withdraw session.prompt_withdrawn"
    # CI-02: a session seals its pull-request link again (an adopted pull request)
    " session.pr_resealed"
)
SPEC_AUDIT_PATTERNS = {
    # 04-crypto.md section 4.7
    "log": "genesis invite invite_revoke accept role wg_create wg_archive grant ungrant device_assign device_unassign"
    " device_assign_org device_unassign_org remove rotate admit agent_add support_grant support_revoke trust"
    " agent_access",  # ADR-4880
    # 02-data-model.md section 2.4.1
    "session": "requested vm_assigning vm_ready sandbox_ready agent_starting prompt_delivering working idle suspended"
    " resuming stopping stopped failed",
    # 02-data-model.md section 2.5
    "operation": "received rejected accepted duplicate denied executing succeeded failed expired",
    # 02-data-model.md section 2.7
    "device_request": "pending delivered answered failed expired",
    # 04-crypto.md section 4.8
    "platform": "root device_invite device_certify device_decertify role_grant role_revoke user_invite"
    " org_platform_access user_certify user_decertify platform_policy org_operator_subscriptions",  # ADR-079
}
# "invitations" of 02-data-model.md section 2.9, made concrete (decisions/CTR-01.md) and credential rotation
# (03-api.md section 4.8); the rejected outbox item of 03-api.md section 6.1 (contracts/changes/HUB-10.md).
DECIDED_AUDIT = (
    "invite.lookup invite.create invite.revoke invite.register invite.release invite.use invite.expire"
    " credential.rotate outbox.rejected agent.confirm agent.claim agent.revoke notification.read"
    # KOR-57, ADR-082 section 5: the conversion of an agent that held its user's identity
    " agent.identity"
    # KOR-57, ADR-082 section 6: the request for a session as main orchestrator and its handover
    " session.orchestrator agent.handover"
    # KOR-40, ADR-063: the request pipeline's rows, read repeats, terminal watching, batched session events and the
    # rows of the formerly unaudited writes.
    " request.refused request.write audit.repeat read.stream.terminal event.append_batch settings.put"
    " auth.passkey_bundle wrap.put agent.pairing"
    # 14-community.md section 4 and ADR-069 decision 5 (KOR-26)
    " community.key_create community.key_request community.key_wrap community.key_reject community.post"
    " community.delete community.mute community.unmute community.moderator_grant community.moderator_revoke"
    # KOR-62: an agent becomes a main orchestrator without a pairing (an account of an agent alone, its recovery).
    " agent.register"
    # ADR-075 section 6
    " task.placement wg.placement"
    # ADR-093 section 5 (KOR-70): the switch of a workgroup VM to the newest golden asked for by hand
    " vm.switch_requested"
    # 13-work-vm.md section 13.6 (contracts/changes/KOR-44.md): watching a platform browser
    " read.stream.browser"
)
# 12-billing.md sections 8 and 10 (contracts/changes/KOR-31.md): credit changes, USD/CHF rates and the export.
KOR31_AUDIT = "credit.changed billing.fx_set billing.export"

# ADR-4755: a platform operator registers or ends an operations source
ADR4755_AUDIT = "ops_source.create ops_source.retire"

ADR544_AUDIT = "terminal.connect terminal.close"
# ADR-904 stage S2c: the hub's decision on a device's use of a mailbox's provider sign-in
ADR904_S2C_AUDIT = "mailbox.use"
# ADR-798 addendum 1: a platform operator creates or ends a GitHub webhook of a GitHub owner
ADR798_WEBHOOKS_AUDIT = "github_hook.create github_hook.retire"
"""ADR-544: the tunnel of the person's terminal on a session's pane joined and ended (metadata only)."""
ADR706_AUDIT = "telegram.status"
"""ADR-706: a change of the state, the claim, the reporting device or the counters of the owner's Telegram bot - a
report of the device of the hosted orchestrator, which sends higher counters alone at most once per window of 300 s
(ADR-063) -, each with the former device and the counters it replaced when it replaced them, or a new version of the
record with the same bot set the state back to `unchecked`. The read `read.me.telegram` comes from INDEX.json."""
# ADR-477 section 7 (contracts/changes/ADR-477.md): the operator adds a market price of the USD equivalent.
ADR477_AUDIT = "consumption.price_added"
# ADR-2032 S3a (contracts/changes/ADR-2032-S3a.md): the operator asks the projector to rebuild the GitHub mirror.
ADR2032_S3A_AUDIT = "ghmirror.rebuild"
# ADR-2032 S3b (contracts/changes/ADR-2032-S3b.md): an organization asks for a GitHub owner, an operator confirms it,
# either ends it.
ADR2032_S3B_AUDIT = "github_owner.request github_owner.confirm github_owner.end"
# ADR-608: a linked pull request's new conflict, the session told of it, the session started for it.
ADR608_AUDIT = "pr.conflict"
# ADR-078 (contracts/changes/KOR-47.md): defaults, primary mark and the task's identity; the reads come from INDEX.json.
KOR47_AUDIT = "github.default github.primary task.github_identity runner.operator_github_users"
# ADR-081 section 5 (contracts/changes/KOR-50.md): a session moved to another model access, a task's consent.
KOR50_AUDIT = "session.model_switched task.model_consent"
ADR641_AUDIT = "task.model"
# ADR-084 section 1 (contracts/changes/KOR-48.md): a person's pull-request link and its removal.
KOR48_AUDIT = "pr.linked pr.unlinked"
HOT53_AUDIT = "pr.outcome"
# ADR-650: a device registered that an operation touched a pull request, or a person asked a task to work on one.
ADR650_AUDIT = "pr.involved"
# ADR-087 section 2 (contracts/changes/KOR-58.md): the hub marks and clears the interruption of a session.
KOR58_AUDIT = "session.interrupted session.interruption_ended"
KOR51_AUDIT = "agent_profile.set agent_profile.delete task.agent_profile"
"""Rights profiles (ADR-094): own profiles of an org or a workgroup, the profile of a task."""
# ADR-096 (KOR-56): the support release
KOR56_AUDIT = "support.people support.write support.name"
# ADR-470 (contracts/changes/ADR-470.md): the platform key stored by the operator and wraps stored by a platform device
ADR470_AUDIT = "platform_key.put platform_key.wraps"
# ADR-538 step P1 (contracts/changes/ADR-538.md): the operator stored the central certificate of a platform device;
# step P2: a platform device handed a pending renewal to the central executors, and one of them confirmed it;
# step P4: a platform device handed the hash of a minted GitHub token to them, and one of them confirmed its copy
ADR538_AUDIT = (
    "platform_central.put renewal_handover.put renewal_handover.confirm minted_handover.put minted_handover.confirm"
)
# ADR-1027 (contracts/changes/ADR-1027-credentials.md): a model-access record sealed only to the central executor
# stored or hidden
ADR1027_CREDENTIALS_AUDIT = "central_credential.put central_credential.remove"
ADR538_P3_AUDIT = (
    "relay_grant.put central_secret.put"  # ADR-538 sections 3a and 5 (contracts/changes/ADR-538-P3-relay.md)
)
# ADR-538 section 4c point 1 (contracts/changes/ADR-538-P4-Q3-build-records.md): a build rule stored
ADR538_P4_Q3_AUDIT = "build_rule.put"
# ADR-538 section 4c (contracts/changes/ADR-538-P4-Q3-central-builds.md): a central image build took a new state
ADR538_BUILDS_AUDIT = "central_build.state central_build.read"
# ADR-107 section 5 (contracts/changes/KOR-77.md): the ticket fields of a task changed
KOR77_AUDIT = "task.fields"
# ADR-455 section 4 (contracts/changes/TICKETS.md): a link between two tasks created or deleted, a row on each task
TICKETS_AUDIT = "task.link task.unlink"
# ADR-906 section 1 (contracts/changes/WM-02.md): an admin wrote, archived or restored a workflow or a resolution, or
# gave a topic another workflow; the reads come from INDEX.json.
WM02_AUDIT = (
    "workflow.put workflow.archive workflow.unarchive resolution.put resolution.archive resolution.unarchive"
    " topic.workflow"
)
# ADR-906 section 2 (contracts/changes/WM-03.md): an admin wrote, archived or restored an own issue type, changed the
# types a topic offers or started the keys of a topic; the reads come from INDEX.json.
WM03_AUDIT = "issue_type.put issue_type.archive issue_type.unarchive topic.types topic.keys_start"
# ADR-906 section 3 (contracts/changes/WM-05.md): an admin wrote, archived or restored a board, a board's map followed a
# status that goes, a task's rank changed by a move of many or a spread; the reads come from INDEX.json.
WM05_AUDIT = "board.put board.archive board.unarchive board.remap task.rank"
# ADR-715 (contracts/changes/ADR-715.md): a person pinned a task in "Who started whom" (listed first there), or
# removed the pin.
ADR715_AUDIT = "task.pin task.unpin"
# ADR-906 section 9 (contracts/changes/WM-16a.md): a watch of a task opened or ended, a person named as mentioned in
# an event of a task; the read comes from INDEX.json.
WM16A_AUDIT = "task.watch task.unwatch task.mention"
# ADR-906 section 9 (contracts/changes/WM-16b.md): work was logged on a task (also an edit, which voids the log it
# replaces), a work log was voided; the read comes from INDEX.json.
WM16B_AUDIT = "task.worklog task.worklog_void"
# ADR-906 section 4 (contracts/changes/WM-07.md): sprints; the reads come from INDEX.json
WM07_AUDIT = "sprint.put sprint.start sprint.complete sprint.archive sprint.unarchive sprint.pad"
# ADR-906 section 9 (contracts/changes/WM-09.md): the job dates.due recorded that a task's due day was reached; the read
# of the timeline comes from INDEX.json.
WM09_AUDIT = "task.due"
# ADR-906 section 8 (contracts/changes/WM-14.md): an admin saved or archived a rule, a rule's action offered to start
# an agent on a task, a person answered the offer; the reads come from INDEX.json.
WM14_AUDIT = "rule.put rule.archive task.offer task.offer_answer"
# contracts/changes/work-put-versions.md: an admin switched a rule on or off alone
RULE_SWITCH_AUDIT = "rule.switch"
# ADR-099 section 7 (contracts/changes/KOR-74.md): a session read a mailbox; the reads come from INDEX.json.
KOR74_AUDIT = "mail.read"
KOR75_AUDIT = "task.mode_on task.mode_off task.mode_driver"  # ADR-098 sections 3 and 4
SUPERVISION_AUDIT = "task.supervision"  # ADR-1490 (contracts/changes/PULL-SUPERVISION.md)
STANDSTILL_AUDIT = "task.standstill"  # contracts/changes/ADR-4783.md: a task with open work stands still
MONITOR_AUDIT = "monitor.update monitor.state monitor.wake monitor.run monitor.delivered"  # ADR-940 section 9
MONITOR_OPS_AUDIT = "monitor.check_set monitor.mute"  # ADR-940 P2
MONITOR_NOTICE_AUDIT = "monitor.notice monitor.turn"  # ADR-940 P3
# ADR-1495 (contracts/changes/ADR-1495.md)
MONITOR_SELF_HEAL_AUDIT = "monitor.restart monitor.message monitor.orchestrator"
# ADR-110 section 6 (contracts/changes/DBG-01.md): a session queried the DFX debug endpoint.
DBG01_AUDIT = "dfx.read"
# ADR-524 section 6 (contracts/changes/CFP-01.md): a session deployed to Cloudflare Pages or rolled production back.
CFP01_AUDIT = "cloudflare.pages"
LOKI01_AUDIT = "loki.read logs.release"
"""ADR-775 sections 3 and 5 (contracts/changes/LOKI-01.md): the hub ran a session's log query; an admin released a
workgroup for production logs."""
LOKI02_AUDIT = "loki.claim"
"""ADR-775 section 3 (contracts/changes/LOKI-02.md): the hub decided a claim of a start outside the permitted model
access."""
ADR695_AUDIT = "workgroup.auto_merge pr.auto_merge_setting pr.auto_merge"
"""ADR-695 section 10 (contracts/changes/ADR-695.md): an admin switched auto-merge of a workgroup, a person set it on a
pull-request link, the hub ordered a merge or an attempt ended; the read comes from INDEX.json."""
ADR1088_AUDIT = "pr.auto_fix_setting pr.auto_fix"
"""ADR-1088 sections 7 and 10 (contracts/changes/PR-AUTO-FIX.md): a person set auto-fix of a pull request, or an order
to fix a conflict changed its state; the device's read of its orders comes from INDEX.json."""
HOT28_AUDIT = "session.continued"
"""ADR-070 addendum HOT-28 (contracts/changes/HOT-28.md): the runner continued an interrupted turn itself."""
HOT51_AUDIT = "session.recovered session.recovery_exhausted"
"""ADR-371 (contracts/changes/HOT-51.md): the hub started a failed session again by itself, or gave up."""
STEP_WAKE_AUDIT = "session.wake session.wake_undelivered"
"""ADR-4685 (contracts/changes/STEP-WAKE.md): the hub told a main session the end of a step, or gave that up."""
# rule E-40, ADR-102 (KOR-76): the renewal of a browser session
KOR76_AUDIT = "auth.session_renew"
# ADR-109 section 3 (contracts/changes/ATT-01.md): a member committed an attachment; the reads come from INDEX.json.
ATT01_AUDIT = "attachment.stored"
# ADR-106 section 5: a VNC tunnel joined and ended (metadata only).
ADR106_AUDIT = "vnc.connect vnc.close"
# ADR-5285: the conversation of a person's agent with a session's browser joined and ended (metadata only).
ADR5285_AUDIT = "browser_operate.connect browser_operate.close"
# ADR-113 section 2 (contracts/changes/ADR-113.md): an admin set the workgroups of a company GitHub account.
ADR113_AUDIT = "github.enablement"
# spec 16 section 18.1 (CI-01): one step of the platform's own checks of a pull request head (or, ADR-865, of the
# image build of a branch head)
CI01_AUDIT = "ci.job"
# 03-api.md section 4.9 (contracts/changes/PWA-PUSH.md): a user stored or removed a push subscription; the reads come
# from INDEX.json.
PWA_PUSH_AUDIT = "notification.push_subscribe notification.push_unsubscribe"
# the draft pull request before the code (DRAFT-PR): a task changed a repository for ten minutes without one
DRAFT_PR_AUDIT = "session.pr_missing"
ADR631_AUDIT = "task.moved ci.handover ci.handover_reported ci.handover_cancelled"
"""ADR-631 section 9 (contracts/changes/ADR-631.md): the hub moved a task off a device that was short of room."""
# ADR-433 section 5 (contracts/changes/ORG-SKILLS.md): the organization's skill set of one start of a session
ADR433_AUDIT = "session.skills"
DEVICE_PAUSE_AUDIT = "device.pause device.resume"
"""ADR-075 addendum 11 (contracts/changes/DEVICE-PAUSE.md): a platform operator closed a device for new
sessions or opened it again."""
# ADR-776: a runner device wiped a closed task (or an attempt failed)
TASK_WIPE_AUDIT = "runner.task_wiped"
# ADR-904 stage S1a (contracts/changes/ADR-904.md): the agent vault of ADR-101
ADR904_AUDIT = "vault.put vault.policy vault.revoke vault.use vault.web_request"
"""ADR-904 stages S1a and S1b (contracts/changes/ADR-904.md): the agent vault of ADR-101 and its first use without
seeing, the web request."""
ADR904_S1C_AUDIT = "vault.vm"
"""ADR-904 stage S1c (contracts/changes/ADR-904.md): the owner's release of a vault item into the VMs of a task."""
ADR904_S1D_AUDIT = "vault.confirm vault.ssh"
ADR904_S2A_AUDIT = "mail.write mail.settings mail.use mail.confirm"
"""ADR-904 stage S2a (contracts/changes/ADR-904.md): drafting, sending and labelling mail in a released mailbox, the
owner's settings of it, the hub's decision on each use and the owner's confirmation of a held send."""
"""ADR-904 stage S1d (contracts/changes/ADR-904.md): the owner's confirmation of a session for SSH forwarding and the
forwarding of an SSH key into a work VM job."""
ADR953_AUDIT = "task.queue_wait"
"""ADR-953 (contracts/changes/ADR-953.md): a work VM start of the task is stuck in its device's queue."""
ADR904_S2B_AUDIT = "vault.telegram vault.send vault.decision"
"""ADR-904 stage S2b (contracts/changes/ADR-904.md): reading and sending with the owner's Telegram account, the owner's
confirmation per message switched on or off, and the owner's decision on a held send."""
# ADR-904 stage S4a: the laptop bridge (its use, the owner's switch and the release to a workgroup)
ADR904_S4A_AUDIT = "host.use host.switch host.release"
# pending and unknown: ADR-4759 (contracts/changes/TASK-WAITS.md)
SPEC_TASK_STATES = "scheduling starting working pending unknown idle failed closed"
# 03-api.md section 4.6.2, ADR-075 section 7: reasons of a waiting task beyond the session failure reasons
SPEC_WAITING_REASONS = (
    "no_device platform_access_required wg_vm_limit placement_full placement_offline keys_pending"
    " load_unknown"  # ADR-819 section 6 (contracts/changes/E-71.md): no device reports a fresh load measurement
    " device_outdated"  # ADR-641 section 2 as amended (contracts/changes/TASK-MODEL-PLACEMENT.md)
    " recovering"  # ADR-371 (contracts/changes/HOT-51.md): the hub's automatic next attempt waits for its time
)
# ADR-076 section 1 (KOR-39): category -> (order, reasons).
SPEC_ATTENTION = {
    "needs_decision": (
        "since_asc",
        # ADR-351 (assigned), HOT-53 (merge)
        "question approval connection_missing credit_empty device_missing quota_choice assigned merge"
        " model_refused"  # ADR-4581, moved here by ADR-4759 (contracts/changes/TASK-WAITS.md)
        " confirmation",  # ADR-4759: a send waits until a person confirms it
    ),
    "blocked": (
        "since_desc",
        "session_failed guest_error device_unreachable model_access_missing no_capacity operation_refused"
        " device_failed"  # ADR-087
        " limit_reached"  # ADR-088
        " vm_set_aside"  # HOT-34
        " quota_wait"  # 2026-12-01: no agent works while it waits (before: working)
        " skills_unavailable"  # ADR-433 section 5
        " conflict_untold"  # ADR-608 amendment of 2026-12-12
        " urgency_hold"  # ADR-1148 section 7 (contracts/changes/URGENCY-HOLD.md)
        " pulls_unfinished"  # ADR-1490 (contracts/changes/PULL-SUPERVISION.md)
        " wake_undelivered wake_pending wake_unknown"  # ADR-4685 (contracts/changes/STEP-WAKE.md)
        " pulls_unheard"  # ADR-1517 section 10 (contracts/changes/ADR-1517.md)
        " model_retry"  # ADR-4686: a wait is no work (before: working; contracts/changes/ADR-4686.md)
        " ended_early end_unchecked"  # ADR-4681 section 7 (contracts/changes/ADR-4681-delivered-tasks.md)
        " result_unread pull_missing terminal_open files_unsaved files_unknown",  # ADR-4681 sections 2 and 8
    ),
    "working": ("since_desc", "working operation subagents"),
    # ADR-4759 (contracts/changes/TASK-WAITS.md): what goes on by itself, and a device that does not answer
    "pending": (
        "since_desc",
        "queued starting operation test_vm work_vm github_wait checks mail host subagent quota_wait"
        " urgency_hold device"
        " repair_place",  # ADR-5456 (contracts/changes/ADR-5456.md)
    ),
    "unknown": ("since_desc", "device_silent test_unreported"),
    "done": (
        "since_desc",
        "idle closed unstarted"  # HOT-53: unstarted
        # an open pull request of an idle task (contracts/changes/PULL-LACKS.md)
        " pull_late_silent pull_late_change_unread pull_late_merge_unknown pull_late_carry_pending"
        " pull_late_light_missing pull_late_review2_unread"
        " pull_many_rounds pull_job_again"  # ADR-4718
        " pull_draft pull_conflict pull_checks_red pull_review_defects pull_review_missing"
        " pull_checks_missing pull_checks_running pull_person pull_held pull_undecided pull_unread pull_hub_merge",
    ),
}
# 04-crypto.md section 4.3: (kind, scope, author kind, right).
SPEC_EVENT_MATRIX = [
    ("org.profile", "org", "user", "org_admin"),
    ("wg.profile", "org", "user", "org_admin"),
    ("member.profile", "org", "user", "org_member_self"),
    ("member.name", "org", "user", "org_admin"),
    ("topic.profile", "org", "user", "org_member"),  # ADR-107 section 3 (contracts/changes/KOR-77.md)
    # ADR-455 sections 2, 3 and 6 (contracts/changes/TICKETS.md)
    ("topic.fields", "org", "user", "org_member"),
    ("label.profile", "org", "user", "org_member"),
    ("view.profile", "org", "user", "org_member"),
    ("filter.profile", "org", "user", "org_member"),  # ADR-906 section 6 (contracts/changes/WM-10.md)
    # ADR-906 section 1 (contracts/changes/WM-02.md)
    ("workflow.profile", "org", "user", "org_admin"),
    ("resolution.profile", "org", "user", "org_admin"),
    # ADR-906 section 2 (contracts/changes/WM-03.md)
    ("type.profile", "org", "user", "org_admin"),
    ("topic.key", "org", "user", "org_admin"),
    # ADR-906 section 3 (contracts/changes/WM-05.md)
    ("board.profile", "org", "user", "org_admin"),
    # ADR-906 section 8 (contracts/changes/WM-14.md): an admin saves a rule (D-906-2)
    ("rule.profile", "org", "user", "org_admin"),
    # ADR-906 section 4 (contracts/changes/WM-07.md): planning is every member's (D-906-2)
    ("sprint.profile", "org", "user", "org_member"),
    # ADR-1049 section 2 (contracts/changes/MILESTONES.md): in the scope of their milestone
    ("milestone.profile", "org", "user", "org_member"),
    ("milestone.profile", "wg", "user", "wg_write"),
    ("milestone.item", "org", "user", "org_member"),
    ("milestone.item", "wg", "user", "wg_write"),
    # ADR-906 section 9 (contracts/changes/WM-16b.md)
    ("task.worklog", "wg", "user", "wg_write"),
    # pull-request-records.md, "The to-do list of a task" (contracts/changes/TASK-TODOS.md)
    ("task.todo", "wg", "user", "wg_write"),
    ("device.profile", "org", "user", "org_admin"),
    ("whiteboard.entry", "org", "user", "org_admin"),
    ("whiteboard.edit", "org", "user", "org_admin"),
    ("whiteboard.delete", "org", "user", "org_admin"),
    ("whiteboard.entry", "wg", "user", "wg_write"),
    ("whiteboard.edit", "wg", "user", "wg_write"),
    ("whiteboard.delete", "wg", "user", "wg_write"),
    ("settings.workgroup", "wg", "user", "wg_write"),
    ("settings.skills", "org", "user", "org_admin"),  # ADR-433 section 1 (contracts/changes/ORG-SKILLS.md)
    # ADR-478 section 2 (contracts/changes/ADR-478.md)
    ("rules.org", "org", "user", "org_admin"),
    ("rules.workgroup", "wg", "user", "wg_write"),
    ("support.info", "wg", "user", "wg_release"),  # ADR-096 (contracts/changes/KOR-56.md)
    ("task.meta", "wg", "user", "wg_write"),
    ("task.meta", "wg", "device", "device_assigned_wg"),
    ("task.fields", "wg", "user", "wg_write"),  # ADR-455 section 2 (contracts/changes/TICKETS.md)
    ("task.agent_name", "wg", "user", "wg_write"),
    ("prompt", "wg", "user", "wg_write"),
    ("session.input", "wg", "user", "wg_write"),  # ADR-308 (contracts/changes/E-47.md)
    ("session.output", "wg", "device", "device_assigned_wg_session"),
    ("session.tool", "wg", "device", "device_assigned_wg_session"),
    ("session.hook", "wg", "device", "device_assigned_wg_session"),
    ("session.file", "wg", "device", "device_assigned_wg_session"),
    ("session.status", "wg", "device", "device_assigned_wg_session"),
    ("session.error", "wg", "device", "device_assigned_wg_session"),  # KOR-40, ADR-064 section 5
    # the text log of a local session, by its starter (ADR-308 second revision, contracts/changes/E-47-setup.md)
    ("session.output", "wg", "user", "local_session_starter"),
    ("session.tool", "wg", "user", "local_session_starter"),
    ("session.status", "wg", "user", "local_session_starter"),
    ("operation.params", "wg", "device", "device_assigned_wg"),
    ("operation.result", "wg", "device", "device_assigned_wg"),
    ("platform.read", "wg", "device", "device_assigned_wg"),
    # 13-work-vm.md section 8 (contracts/changes/KOR-29.md)
    ("workvm.run", "wg", "device", "device_assigned_wg_session"),
    ("workvm.state", "wg", "device", "device_assigned_wg_session"),
    # ADR-080 section 1 (contracts/changes/KOR-43.md)
    ("test.run", "wg", "device", "device_assigned_wg_session"),
    # ADR-085, 13-work-vm.md section 13.5 (contracts/changes/KOR-44.md)
    ("browser.action", "wg", "device", "device_assigned_wg_session"),
    ("browser.state", "wg", "device", "device_assigned_wg_session"),
    # ADR-325, 17-dedicated-mac.md section 8
    ("mac.state", "wg", "device", "device_assigned_wg_session"),
    ("ci.check", "wg", "device", "device_ci_run"),  # ADR-691 (contracts/changes/CI-03.md)
    ("pr.fix_instruction", "wg", "device", "device_assigned_wg_session"),  # ADR-1088 section 10
]
# 03-api.md section 10 (event bodies): every kind.
SPEC_EVENT_KINDS = (
    "org.profile wg.profile member.profile member.name topic.profile device.profile task.meta task.agent_name prompt"
    " session.input"
    " whiteboard.entry"
    " whiteboard.edit whiteboard.delete settings.workgroup"
    " settings.skills"  # ADR-433 section 1
    " support.info session.output session.tool session.hook"
    " session.file"
    " session.status session.error operation.params operation.result platform.read workvm.run"
    " workvm.state test.run browser.action browser.state mac.state"
    " rules.org rules.workgroup"  # ADR-478 section 2
    " topic.fields label.profile view.profile task.fields"  # ADR-455 (contracts/changes/TICKETS.md)
    " ci.check"  # ADR-691
    " filter.profile"  # ADR-906 section 6 (contracts/changes/WM-10.md)
    " workflow.profile resolution.profile"  # ADR-906 section 1 (contracts/changes/WM-02.md)
    " type.profile topic.key"  # ADR-906 section 2 (contracts/changes/WM-03.md)
    " board.profile"  # ADR-906 section 3 (contracts/changes/WM-05.md)
    " sprint.profile"  # ADR-906 section 4 (contracts/changes/WM-07.md)
    " pr.fix_instruction"  # ADR-1088 section 10 (contracts/changes/PR-AUTO-FIX.md)
    " milestone.profile milestone.item"  # ADR-1049 section 2 (contracts/changes/MILESTONES.md)
    " task.worklog"  # ADR-906 section 9 (contracts/changes/WM-16b.md)
    " task.todo"  # pull-request-records.md (contracts/changes/TASK-TODOS.md)
    " rule.profile"  # ADR-906 section 8 (contracts/changes/WM-14.md)
)


def common_enum(contracts: Contracts, name: str) -> list[str]:
    values: list[str] = contracts.schemas["common.json"]["$defs"][name]["enum"]
    return values


def test_error_codes() -> None:
    document = enum_file("error-codes.json")
    rows = document["codes"]
    codes = [row["code"] for row in rows]
    assert len(set(codes)) == len(codes)
    expected = {code: [status] for status, text in SPEC_ERRORS.items() for code in text.split()}
    expected["size_exceeded"] = SPEC_SIZE_EXCEEDED
    expected |= {code: [] for code in SPEC_CLIENT_ONLY.split()}
    assert {row["code"]: row["statuses"] for row in rows} == expected
    for row in rows:
        assert set(row) == {"code", "statuses", "origin", "source"}
        assert row["origin"] == ("client" if row["code"] in SPEC_CLIENT_ONLY.split() else "hub")
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,63}", row["code"])
    assert set(SPEC_CRYPTO.split()) <= set(codes)


def test_error_codes_fit_the_error_body(contracts: Contracts) -> None:
    for row in enum_file("error-codes.json")["codes"]:
        if row["origin"] == "hub":
            contracts.validate("api/error.response.json", {"error": row["code"]})


@pytest.mark.parametrize(
    ("name", "key", "spec"),
    [
        ("operation-error-codes.json", "codes", SPEC_OPERATION_ERRORS),
        ("session-failure-reasons.json", "reasons", SPEC_SESSION_FAILURES),
        ("outbox-item-kinds.json", "kinds", SPEC_OUTBOX_KINDS),
    ],
)
def test_closed_lists(name: str, key: str, spec: str) -> None:
    document = enum_file(name)
    assert set(document) == {"description", key}
    assert document[key] == spec.split()


def read_tools() -> list[str]:
    return [tool for tool in SPEC_MCP_TOOLS.split() if tool != "request_operation"]


def expand(spec: str) -> list[str]:
    out: list[str] = []
    for action in spec.split():
        if action == "read.session.<tool>":
            reads = [f"read.session.{tool}" for tool in read_tools()]
            out += [read for read in reads if read not in spec.split()]  # one named by itself stands where it is named
        else:
            out.append(action)
    return out


def test_outbox_audit_actions() -> None:
    document = enum_file("outbox-audit-actions.json")
    assert document["actions"] == expand(SPEC_OUTBOX_AUDIT)


DEVICE_RETIRE_AUDIT = "device.retire"
DEVICE_CLASS_AUDIT = "device.vm_class"
DEVICE_DECISION_AUDIT = "device.decision"  # ADR-820, WP-00 (contracts/changes/ADR-820-DECISIONS.md)
"""The device classes of the owner decision of 2026-12-14 (contracts/changes/VM-PACKAGES.md): a platform operator
set the class of a device."""
"""ADR-1006 (contracts/changes/DEVICE-RETIRE.md): a platform operator retired a device that will not return."""
DIRECT_MESSAGES_AUDIT = "direct_message.send"
"""ADR-1050 (contracts/changes/DIRECT-MESSAGES.md): a direct message between two members was stored."""
MILESTONES_AUDIT = (
    "milestone.create milestone.edit milestone.cancel milestone.pr_link milestone.pr_unlink milestone.task_link"
    " milestone.task_unlink milestone.item_add milestone.item_remove milestone.item_done milestone.item_undone"
    " milestone.state"
)
"""ADR-1049 section 6 (contracts/changes/MILESTONES.md): every change of a milestone and every transition the hub
recorded; the reads come from INDEX.json."""
CONTEXT_OVERFLOW_AUDIT = "session.context_fact"
# ADR-1027 (contracts/changes/ADR-1027.md): an admin changes the default combination of a workgroup
ADR1027_AUDIT = "workgroup.agent_default"
"""ADR-064 section 1a (contracts/changes/CONTEXT-OVERFLOW.md): a fact of a conversation that no longer fits."""
ADR1012_AUDIT = "task.handling org.task_handling"
"""ADR-1012 (contracts/changes/ADR-1012.md): a task's handling and the organization's setting changed."""
ADR1164_AUDIT = "org.ai_value_settings"
"""ADR-1164 (contracts/changes/AI-VALUE.md): the prices per subscription tier or the tiers of subscriptions changed."""
REPO_OVERVIEW_AUDIT = "repo_watch.add repo_watch.remove"
"""ADR-1035 section 1 (contracts/changes/ADR-1035.md): an org admin adds or removes a watched repository."""
REPO_READER_REMOVED_AUDIT = "read.device.repo_overview"
"""ADR-1137 section 9 (contracts/changes/ADR-1035.md, "Removal of the device reader"): the route of this read is gone,
and the action stays so the audit rows stored while it existed keep a known action."""
PULL_IGNORE_AUDIT = "pull_ignore.add pull_ignore.remove"
"""ADR-1035 amendment 1 as ADR-1137 re-keys it (contracts/changes/ADR-1035.md): a member ignores a pull request of a
core repository in their own reads or no longer does."""
ADR1516_AUDIT = "org.pull_overview"
"""ADR-1516 (contracts/changes/ADR-1516.md): an admin changed the organization's list of the open pull request
overview."""
ADR2813_AUDIT = "org.unique_name"
"""ADR-2813 (contracts/changes/ADR-2813.md): an admin set, changed or removed the organization's unique name."""
MERGE_RULES_AUDIT = "org.merge_rule"
"""ADR-1153, amendment of 2026-12-26 (contracts/changes/ADR-1153-merge-rules.md): an admin changed when the hub merges
the pull requests of a repository into a base."""
RELEASE_BRANCHES_AUDIT = "org.release_branches"
"""ADR-3800, amendment of 2026-12-29 (contracts/changes/ADR-3800.md): an admin changed the organization's release
branches."""
PR_AGE_RESPONSIBLE_AUDIT = "pr.assignee"
"""contracts/changes/PR-AGE-RESPONSIBLE.md: a member set the responsible person of a pull-request link."""
PR_LINK_PULLS_AUDIT = "pr.named"
"""contracts/changes/PR-LINK-PULLS.md: a member named the pull request of a link to the hub (ADR-1316 D-2)."""
PR_LINK_SAME_AUDIT = "pr.same"
"""contracts/changes/PR-LINK-SAME.md: a device or a member named the tags of one pull request under several epochs, and
the hub marked a link with the oldest link of that pull request."""
PULL_RECORDS_MERGE_HELD_AUDIT = "pr.merge_held"
"""contracts/changes/PULL-RECORDS-MERGE-HELD.md: the hub keeps why it does not merge a pull request outside the core
repositories, and who can."""
ADR1106_AUDIT = "mac_booking.end mac_booking.book mac_booking.assign"
"""A member books a dedicated Mac for an agent, gives it to another agent or ends it after its minimum period
(ADR-1106)."""
ADR1433_AUDIT = "workgroup.merge_order workgroup.merge_order_end"
"""An admin of the organization sets or ends a merge order of a person (ADR-1433, contracts/changes/ADR-1433.md)."""
ADR1660_AUDIT = "workgroup.merge_grant workgroup.merge_grant_revoke org.merge_freeze pr.merge_request"
"""An admin sets or revokes a merge grant or freezes the organization's merges, and a merge request changes its state
(ADR-1660, contracts/changes/ADR-1660.md)."""
MERGE_MANAGER_AUDIT = "org.merge_manager org.merge_manager_end"
"""An admin appoints or ends a merge manager, who sets merge grants and freezes merges as every admin does (ADR-1660,
owner decisions of 2026-12-18 and 2026-12-29, contracts/changes/ADR-1660.md)."""
RELEASE_APPROVAL_AUDIT = "pr.release_approval pr.release_exception"
"""A release request of DFXswiss/agent got a verified approval, was ordered by the second one or was voided, or its
approval excepted the open checks of exactly its head (ADR-1821, contracts/changes/ADR-1821.md)."""
RELEASE_REVIEWS_AUDIT = "pr.release_review_run read.org.release_reviews"
"""A review of a release a person started, its result or its end, and the read of their states
(contracts/changes/RELEASE-REVIEWS.md)."""
PERSON_ACTS_AUDIT = "pr.person_act read.org.person_acts read.org.person_act"
"""A person acts on GitHub through their own account past the platform's conditions, what came of it, and the read of
what they may do on a pull request (ADR-3726, contracts/changes/ADR-3726.md) and of one act of theirs (ADR-3819,
contracts/changes/ADR-3726-ANY-REPOSITORY.md)."""
MERGE_CONSTRAINTS_AUDIT = "workgroup.merge_constraints"
"""A person publishes a workgroup's merge constraints (never a device, KONZEPT E-88), which the hub keeps for its own
merges (ADR-1316 D-7, amendment of 2026-12-19, contracts/changes/ADR-1660.md)."""
URGENCY_HOLD_AUDIT = "session.urgency_held session.urgency_released"
"""ADR-1148 section 8 (contracts/changes/URGENCY-HOLD.md): the hub held a main session by its task's urgency while
the free subscription quota of its organization was low, and released it."""
ADR1316_P9B_AUDIT = "session.moved_target session.target_moved"
"""The hub decided a case of the moved-target check, or a device reported its answer delivered or a matched turn end
(ADR-1316 P9b, contracts/changes/ADR-1316-P9b.md)."""
EARLY_STOP_AUDIT = "session.early_stop session.stopped_early"
"""The hub decided a case of the early-stop check, or a device reported its continuation delivered or an early stop
(#2194, contracts/changes/EARLY-STOP.md)."""
ADR4686_AUDIT = "session.model_wake"
"""The hub planned, a device delivered or the hub gave up a continuation after a refusal of the model provider
(contracts/changes/ADR-4686.md)."""
ADR4681_AUDIT = "session.turn_checked session.rest"
"""A device reported what it proved about a main session at rest (ADR-4681, contracts/changes/ADR-4681-session-rest.md):
its guest checked the end of the turn; whether git holds its files and whether a terminal is attached."""
ADR1517_AUDIT = "pr.unattended"
"""The guard of open pull requests ordered a notice, a start or gave up on a head, or a device reported its notice
delivered (ADR-1517, contracts/changes/ADR-1517.md)."""
ADR1776_AUDIT = "run_stream.connect run_stream.close"
"""contracts/changes/ADR-1776.md: the stream of a placed run (rule E-92)."""
ADR1759_AUDIT = "github.installation"
"""An admin of the organization chose or cleared the installation of the GitHub App its company record holds (ADR-1759
section 1)."""
STEP_CONFIRMATION_AUDIT = "auth.step_confirmation"
"""A step confirmation of the person was requested by an agent's refused request, confirmed or declined, or used by the
agent's repeated request (ADR-1750 gap G1, contracts/changes/STEP-CONFIRMATION.md)."""
ORCHESTRATION_AUDIT = "orchestration.claim orchestration.lead orchestration.pass orchestration.watch"
"""An orchestrator of a user took, handed over or ended the claim on the passes or a lead, or changed the watched tasks
(contracts/changes/ORCHESTRATOR-CLAIM.md), or a pass of the hosted one was ordered, delivered, cancelled, paused or
resumed (contracts/changes/ORCHESTRATOR-PASSES.md); the reads come from INDEX.json."""
ADR1778_HEAD_READ_AUDIT = "github.head_read_installation"
"""An admin of the organization authorized or withdrew one more installation of the GitHub App its company record holds
for the central builds' head read (ADR-1778 section 9)."""
ADR849_DEPLOY_AUDIT = "deploy.target deploy.entry deploy.auth_refused"
"""A member creates, re-staffs or retires a deploy target, the hub stores an entry of its sealed mailbox, and refuses a
device request (ADR-849 sections 3, 4 and 8, contracts/changes/ADR-849.md)."""
ADR4679_AUDIT = "branch.red"
"""The hub opened, changed or closed the red phase of a listed branch (ADR-4679, contracts/changes/ADR-4679.md)."""
ADR4983_AUDIT = "branch.repair org.repair_owner"
"""A step of the repair the hub orders for a cause of a red branch, and who owns the tasks it creates for it (ADR-4983,
contracts/changes/ADR-4983.md)."""
ADR4979_AUDIT = "branch.notice"
"""The hub told people that a listed branch is red or green again (ADR-4979, contracts/changes/ADR-4979.md)."""
ADR1914_AUDIT = "github.quota_wait"
"""Something waited for a GitHub quota, a defect by the owner's rule of 2026-12-21 (ADR-1914,
contracts/changes/ADR-1914.md)."""
# ADR-1892: the transfer of subscriptions between a user and an organization
ADR1892_AUDIT = "subscription.transfer_start subscription.transfer_item"
ORG_KAS_AUDIT = "credential.reveal"
"""An active admin's client showed the person the password of the organization's KAS login (ADR-418 as amended on
2026-12-23, contracts/changes/ORG-KAS.md)."""
ADR940_TAKEOVER_AUDIT = "agent.takeover"
"""The takeover of a parked hosted orchestrator by the next main session of its task (ADR-940 section 7, 2026-12-22)."""
ADR4880_AUDIT = "agent.proof"
"""An agent with full access proved an act with its own key, in place of a passkey (contracts/changes/ADR-4880.md)."""
FOLLOW_RETRY_AUDIT = "task.follow_retry"
"""A person took a task's failed sub-task follow up again (ADR-906 section 2, contracts/changes/FOLLOW-RETRY.md)."""
TOPIC_MOVE_AUDIT = "topic.move_retry"
"""An admin took a topic's failed move of its tasks up again (ADR-906 section 1, contracts/changes/TOPIC-MOVE.md)."""
ML03_LAUNCHER_AUDIT = "device.launcher_order"
"""An order of the hub's queue for the minimal VM launcher was queued, ended by the device's result or expired
(ADR-2020 section 4, contracts/changes/ML-03.md)."""
ADR1661_PARITY_AUDIT = "pr.parity"
"""The hub compared the recorded pull request intents of a core repository with what happened on a day (ADR-1661
section 6 step 3, contracts/changes/ADR-1661.md)."""
ADR2925_AUDIT = "pr.note"
"""A device reported the notes about a pull request delivered to its responsible task (ADR-2925,
contracts/changes/ADR-2925.md)."""
TASK_TODOS_AUDIT = "task.todo_add task.todo_done task.todo_drop task.todo_reopen"
"""A person or a session added a to-do to a task or marked it done, or a person dropped it or opened it again
(pull-request-records.md, "The to-do list of a task", contracts/changes/TASK-TODOS.md); the reads come from
INDEX.json."""
CI_START_AUDIT = "pr.ci_start"
"""A member asked for a start of checks, the hub refused it, or the CI controller ended it
(pull-request-records.md, "The comments end", contracts/changes/CI-START.md); the reads come from INDEX.json."""
WORKFLOW_RUN_AUDIT = "pr.workflow_run"
"""A step of a user's start or re-run of a permitted workflow (contracts/changes/WORKFLOW-RUNS.md); the reads come from
INDEX.json."""
ADR2852_AUDIT = (
    "measuring_run.start measuring_run.stop measuring_run.standstill measuring_run.standstill_over"
    " measuring_setting.set"
)
"""An admin of the organization started or stopped a measuring run of develop by hand or set its task, or the hub
noticed that a run stands still or no longer does (ADR-2852, contracts/changes/ADR-2852.md); the read comes from
INDEX.json."""
HUB_LEADS_AUDIT = "workgroup.hub_leads"
"""An admin of the organization set whether the hub leads the pull requests of a workgroup
(contracts/changes/HUB-LEADS.md); the read comes from INDEX.json."""
PULL_MERGE_RELEASE_AUDIT = "pr.merge_release"
TASK_MERGE_RELEASE_AUDIT = "task.merge_release"
"""ADR-1153, amendment of 2026-12-30 (contracts/changes/MERGE-RELEASES.md): an admin released one pull request or one
task to merge after Review 1, or took it back; the two reads come from INDEX.json."""
MERGE_OWNERS_AUDIT = "org.merge_owner"
"""ADR-695, addendum of 2026-12-28 (contracts/changes/ORG-MERGE-OWNERS.md): an admin changed whether the hub merges the
finished pull requests of a person at once; the read comes from INDEX.json."""
ADR4753_AUDIT = "ops.log_access"
"""The log store answers the hub's login otherwise than before (ADR-4753, contracts/changes/platform-operations.md); the
read comes from INDEX.json."""
ADR4767_AUDIT = "pr.rules_release"
"""An admin of a repository released one pull request that changes rules documents alone (ADR-4767,
contracts/changes/ADR-4767.md)."""
ADR5556_AUDIT = "telegram.inbox"
"""The hub stored sealed messages of the linked Telegram account for an agent with full access, or removed them after
seven days or with the revocation of the agent (ADR-5556, contracts/changes/ADR-5556.md); the read comes from
INDEX.json."""
NOT_CHANGE_AUDIT = frozenset({"SPEC_OUTBOX_AUDIT"})
"""`*_AUDIT` constants that are no audit actions of a change (the outbox list has its own test)."""


def change_audit() -> set[str]:
    """The actions of every `<change>_AUDIT` constant of this module (HOT-43). A change adds its own constant and
    nothing else: the union used to be one hand-written expression that every such change extended at the same line,
    so two of them always conflicted there."""
    return {
        action
        for name, value in globals().items()
        if name.endswith("_AUDIT") and name not in NOT_CHANGE_AUDIT and isinstance(value, str)
        for action in value.split()
    }


def test_every_change_audit_constant_counts() -> None:
    assert {"credit.changed", "dfx.read", "vnc.close", "agent.register"} <= change_audit()
    assert "read.session.<tool>" not in change_audit()


def test_audit_actions(index: dict[str, Any]) -> None:
    document = enum_file("audit-actions.json")
    actions = [row["action"] for row in document["actions"]]
    assert len(set(actions)) == len(actions)
    for row in document["actions"]:
        assert set(row) == {"action", "group"}
        assert re.fullmatch(r"[a-z_]+(\.[a-z_]+)+", row["action"]), row
    expected = set(SPEC_AUDIT_FIXED.split()) | change_audit()
    for prefix, values in SPEC_AUDIT_PATTERNS.items():
        expected |= {f"{prefix}.{value}" for value in values.split()}
    expected |= {f"read.{e['read_resource']}" for e in index["endpoints"] if e["read_resource"]}
    expected |= {f"read.session.{tool}" for tool in read_tools()}
    assert set(actions) == expected
    assert set(enum_file("outbox-audit-actions.json")["actions"]) <= set(actions)


def test_session_states(contracts: Contracts) -> None:
    document = enum_file("session-states.json")
    states = SPEC_AUDIT_PATTERNS["session"].split()
    assert document["states"] == states
    assert common_enum(contracts, "session_state") == states
    assert document["initial"] == "requested"
    assert document["terminal"] == ["stopped", "failed"]
    assert document["milestones"] == {"ready_at": "prompt_delivering", "first_working_at": "working"}
    transitions = document["transitions"]
    assert list(transitions) == states
    chain = states[:7]
    for before, after in itertools.pairwise(chain):
        assert after in transitions[before]
    assert {"idle"} <= set(transitions["working"])
    assert {"working", "suspended"} <= set(transitions["idle"])
    assert "resuming" in transitions["suspended"]
    assert {"working", "suspended"} <= set(transitions["resuming"])
    assert transitions["stopping"] == ["stopped", "failed"]
    for state in states:
        assert set(transitions[state]) <= set(states)
        if state in ("stopped", "failed"):
            assert transitions[state] == []
        else:
            assert "failed" in transitions[state]


def test_task_states(contracts: Contracts) -> None:
    document = enum_file("task-states.json")
    assert document["states"] == SPEC_TASK_STATES.split()
    assert common_enum(contracts, "task_state") == SPEC_TASK_STATES.split()
    assert document["terminal"] == ["closed"]
    assert set(document["scheduling_reasons"]) <= set(SPEC_SESSION_FAILURES.split()) | set(SPEC_WAITING_REASONS.split())
    assert common_enum(contracts, "task_waiting_reason") == SPEC_WAITING_REASONS.split()
    assert set(document["scheduling_categories"]) == set(document["scheduling_reasons"])
    assert set(document["scheduling_categories"].values()) == {
        "waiting_for_capacity",
        "waiting_for_device",
        "waiting_for_credit",
        "interrupted",  # ADR-087
    }


def test_operation_and_request_states(contracts: Contracts) -> None:
    assert common_enum(contracts, "operation_state") == SPEC_AUDIT_PATTERNS["operation"].split()
    assert common_enum(contracts, "request_state") == SPEC_AUDIT_PATTERNS["device_request"].split()
    defs = contracts.schemas["common.json"]["$defs"]
    log_types = [schema["properties"]["type"]["const"] for name, schema in defs.items() if name.startswith("log_body_")]
    assert sorted(set(log_types)) == sorted(SPEC_AUDIT_PATTERNS["log"].split())
    platform_types = [
        schema["properties"]["type"]["const"] for name, schema in defs.items() if name.startswith("platform_body_")
    ]
    assert platform_types == SPEC_AUDIT_PATTERNS["platform"].split()


def test_schema_enums_equal_the_closed_lists(contracts: Contracts) -> None:
    """The schemas reference the closed lists (03-api.md section 11) through enums of common.json."""
    hub = [row["code"] for row in enum_file("error-codes.json")["codes"] if row["origin"] == "hub"]
    assert common_enum(contracts, "hub_error_code") == hub
    assert common_enum(contracts, "operation_error_code") == enum_file("operation-error-codes.json")["codes"]
    assert common_enum(contracts, "session_failure_reason") == enum_file("session-failure-reasons.json")["reasons"]
    assert sorted(common_enum(contracts, "event_kind")) == sorted(SPEC_EVENT_KINDS.split())


def test_event_kind_matrix(contracts: Contracts) -> None:
    document = enum_file("event-kinds.json")
    rows = document["kinds"]
    matrix = [(row["kind"], row["scope"], author, row["right"]) for row in rows for author in row["authors"]]
    assert sorted(matrix) == sorted(SPEC_EVENT_MATRIX)
    assert set(document["rights"]) == {right for *_, right in SPEC_EVENT_MATRIX}
    assert document["notify_allowed"] == ["whiteboard.entry"]
    assert document["size_limits"] == {"default_ct_bytes": 262144}
    kinds = sorted({row["kind"] for row in rows})
    assert kinds == sorted(SPEC_EVENT_KINDS.split())
    assert sorted(common_enum(contracts, "event_kind")) == kinds
    rules = {"empty", "set", "scope_id", "target", "author", "device", "entry", "operation", "read_target", "subject"}
    for row in rows:
        assert set(row) <= {"kind", "scope", "authors", "right", "header", "note"}
        assert set(row["header"]) <= {"wg", "task", "session", "ref"}
        assert set(row["header"].values()) <= rules
    by_kind = {(row["kind"], row["scope"], tuple(row["authors"])): row["header"] for row in rows}
    # 03-api.md section 10: task.meta and prompt address the task (session="" and ref="").
    for kind in ("task.meta", "task.fields", "task.agent_name", "prompt"):
        assert by_kind[(kind, "wg", ("user",))]["session"] == "empty"
        assert by_kind[(kind, "wg", ("user",))]["ref"] == "empty"
    # 04-crypto.md section 4.3: wg.profile names its target in wg; member.profile ref = author;
    # device.profile ref = device.
    assert by_kind[("wg.profile", "org", ("user",))]["wg"] == "target"
    assert by_kind[("member.profile", "org", ("user",))]["ref"] == "author"
    assert by_kind[("device.profile", "org", ("user",))]["ref"] == "device"
    # ADR-073: member.name names a user or a user invitation of the org at lh
    assert by_kind[("member.name", "org", ("user",))]["ref"] == "subject"
    assert by_kind[("operation.result", "wg", ("device",))]["ref"] == "operation"
    for row in rows:
        if row["scope"] == "org" and row["kind"] != "wg.profile":
            assert row["header"]["wg"] == "empty", row


def test_attention_categories(contracts: Contracts) -> None:
    document = enum_file("attention.json")
    assert set(document) == {"description", "categories"}
    rows = document["categories"]
    for row in rows:
        assert set(row) == {"category", "order", "reasons"}, row
    assert {row["category"]: (row["order"], row["reasons"]) for row in rows} == {
        category: (order, reasons.split()) for category, (order, reasons) in SPEC_ATTENTION.items()
    }
    assert [row["category"] for row in rows] == list(SPEC_ATTENTION)
    assert common_enum(contracts, "attention_category") == list(SPEC_ATTENTION)
    row_schema = contracts.schemas["api/objects.json"]["$defs"]["attention_row"]
    # every field is required except `wait_until` (ADR-4783: only a record that stores a time carries it), `work_state`
    # (DFX-WORK-STATES), `hub_next` and `stands_since` (ADR-4783), all additive and absent from an older hub, and
    # `pulls_unfinished` (ADR-1517 section 10: only the record of a failed task whose wakes are used up carries it)
    optional = {"wait_until", "work_state", "hub_next", "stands_since", "pulls_unfinished"}
    assert row_schema["required"] == [name for name in row_schema["properties"] if name not in optional]
    for row in rows:
        for reason in row["reasons"]:
            assert check_reason(contracts, reason), reason


def check_reason(contracts: Contracts, reason: str) -> bool:
    pattern: str = contracts.schemas["common.json"]["$defs"]["attention_reason"]["pattern"]
    return re.fullmatch(pattern.removeprefix("^").removesuffix("$"), reason) is not None


def test_ui_views() -> None:
    """The view types of the UI health report (ADR-086 section 5): names of the report's pattern, every type with its
    route patterns, the fallback last, increasing buckets and the limits the hub applies."""
    document = enum_file("ui-views.json")
    assert set(document) == {"description", "views", "fallback", "patterns", "buckets_ms", "limits"}
    views = document["views"]
    assert len(set(views)) == len(views) <= document["limits"]["views_per_report"]
    for view in views:
        assert re.fullmatch(r"[a-z]+(-[a-z]+)*(\.[a-z]+(-[a-z]+)*)?", view), view
        assert len(view) <= 64, view
    assert views[-1] == document["fallback"] == "other"
    assert list(document["patterns"]) == views
    patterns = [pattern for found in document["patterns"].values() for pattern in found]
    assert len(set(patterns)) == len(patterns)
    assert all(pattern == "*" or pattern.startswith("/") for pattern in patterns)
    buckets = document["buckets_ms"]
    assert buckets[0] == 200
    assert buckets == sorted(set(buckets))
    assert document["limits"]["max_bucket"] == len(buckets) - 1
    assert document["limits"]["body_bytes"] == 8192


def test_enum_files_are_described() -> None:
    names = sorted(path.name for path in ENUMS.glob("*.json"))
    assert names == [
        "attention.json",
        "audit-actions.json",
        "auto-fix-reasons.json",
        "auto-fix-states.json",
        "auto-merge-reasons.json",
        "error-codes.json",
        "event-kinds.json",
        "milestone-reasons.json",
        "operation-error-codes.json",
        "outbox-audit-actions.json",
        "outbox-item-kinds.json",
        "session-failure-reasons.json",
        "session-states.json",
        "task-states.json",
        "ui-views.json",
    ]
    for name in names:
        assert enum_file(name)["description"]


SPEC_AUTO_MERGE_REASONS = (
    "workgroup_off no_merge_account read_throttled read_failed not_tied not_core not_read_yet unread not_admin"
    " not_eligible closed waits_for earlier_open no_change_yet draft fork release_base base_not_allowed draft_hold"
    " guard review1 review2 checks migrations not_mergeable changes_requested pr_text merge_criteria"
    " protected_path rules_mixed rules_release merge_method approvals named_checks quiet_time files_unread heavy_rows"
    " summary_missing ready_writer_unavailable ready_stopped ready_unread executor_unavailable out_of_scope"
    " constraints_unjudged refused outdated stopped"
)
"""contracts/changes/ADR-695.md "Reasons" and contracts/changes/ADR-1276.md (`not_eligible`): the conditions in the
order the hub checks them, then what holds only the Ready of a draft, then the reasons a hand-over to the merge executor
fails (WP-29a), then the outcomes."""


def test_milestone_reasons(contracts: Contracts) -> None:
    """ADR-1049 section 3: the reason codes in their order, the enum of the API and the codes of the audit detail."""
    document = enum_file("milestone-reasons.json")
    assert set(document) == {"description", "reasons"}
    assert document["reasons"] == ["due_soon", "pr_closed", "pr_missing", "empty", "prs_open", "items_open"]
    assert common_enum(contracts, "milestone_reason") == document["reasons"]
    pattern = contracts.schemas["audit/milestone.state.json"]["properties"]["reasons"]["pattern"]
    assert all(reason in pattern for reason in document["reasons"])


def test_auto_merge_reasons(contracts: Contracts) -> None:
    document = enum_file("auto-merge-reasons.json")
    assert set(document) == {"description", "reasons"}
    assert document["reasons"] == SPEC_AUTO_MERGE_REASONS.split()
    defs = contracts.schemas["api/objects.json"]["$defs"]
    assert defs["auto_merge_reason"]["enum"] == document["reasons"]
    detail = contracts.schemas["audit/pr.auto_merge.json"]["properties"]["reason"]["anyOf"][0]
    assert detail["enum"] == document["reasons"]
