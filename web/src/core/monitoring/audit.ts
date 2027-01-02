// The audit view (03-api.md section 4.11, 06-web.md section 9.2): filters, pages and the chain verification. The hub
// filters by `action` (an action or a dotted group: `operation` matches `operation.*`), `actor`, `task`, `session`,
// `wg`, `on_behalf_of` (the person whose instruction an agent followed, ADR-095 section 4) and the time window
// `from`/`to` (both inclusive; rule E-58: the hub applies it, this client only sends it), and pages newest first with
// the opaque cursor `before`.
//
// Filters live in the URL query of the screen (`?action=log&wg=…&from=…`), so a filtered view can be linked; values
// that are not well-formed are dropped before any request.
//
// An actor `main_agent` / `subagent` is a session (ADR-095 section 4); the page's `actors` map names its task and the
// handles the hub computed (`agentActor`), from which the view writes "Main agent <name> #42 on behalf of <person>".
import { formatTime } from '../encoding/time';
import type { HubView } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';

/** The closed list of audit actions, a copy of `contracts/enums/audit-actions.json` (a test compares them). */
export const AUDIT_ACTIONS: readonly string[] = [
  'agent.claim',
  'agent.confirm',
  'agent.handover',
  'agent.identity',
  'agent.pairing',
  'agent.proof',
  'agent.register',
  'agent.revoke',
  'agent.takeover',
  'agent_profile.delete',
  'agent_profile.set',
  'attachment.stored',
  'audit.repeat',
  'auth.login',
  'auth.passkey_add',
  'auth.passkey_bundle',
  'auth.passkey_remove',
  'auth.recovery',
  'auth.refused',
  'auth.register',
  'auth.session_end',
  'auth.session_renew',
  'auth.step_confirmation',
  'billing.export',
  'billing.fx_set',
  'board.archive',
  'board.put',
  'board.remap',
  'board.unarchive',
  'branch.notice',
  'branch.red',
  'branch.repair',
  'browser_operate.close',
  'browser_operate.connect',
  'build_rule.put',
  'central_build.read',
  'central_build.state',
  'central_credential.put',
  'central_credential.remove',
  'central_secret.put',
  'ci.handover',
  'ci.handover_cancelled',
  'ci.handover_reported',
  'ci.job',
  'cloudflare.pages',
  'community.delete',
  'community.key_create',
  'community.key_reject',
  'community.key_request',
  'community.key_wrap',
  'community.moderator_grant',
  'community.moderator_revoke',
  'community.mute',
  'community.post',
  'community.unmute',
  'consumption.price_added',
  'credential.delete',
  'credential.put',
  'credential.reveal',
  'credential.rotate',
  'credit.changed',
  'deploy.auth_refused',
  'deploy.entry',
  'deploy.target',
  'device.certify',
  'device.connect',
  'device.decision',
  'device.disconnect',
  'device.enroll',
  'device.launcher_order',
  'device.pause',
  'device.resume',
  'device.retire',
  'device.vm_class',
  'device_request.answered',
  'device_request.delivered',
  'device_request.expired',
  'device_request.failed',
  'device_request.pending',
  'dfx.read',
  'direct_message.send',
  'event.append',
  'event.append_batch',
  'ghmirror.rebuild',
  'github.default',
  'github.enablement',
  'github.head_read_installation',
  'github.installation',
  'github.primary',
  'github.quota_wait',
  'github_hook.create',
  'github_hook.retire',
  'github_owner.confirm',
  'github_owner.end',
  'github_owner.request',
  'hook.denied',
  'host.release',
  'host.switch',
  'host.use',
  'invite.create',
  'invite.expire',
  'invite.lookup',
  'invite.register',
  'invite.release',
  'invite.revoke',
  'invite.use',
  'issue_type.archive',
  'issue_type.put',
  'issue_type.unarchive',
  'log.accept',
  'log.admit',
  'log.agent_access',
  'log.agent_add',
  'log.device_assign',
  'log.device_assign_org',
  'log.device_unassign',
  'log.device_unassign_org',
  'log.genesis',
  'log.grant',
  'log.invite',
  'log.invite_revoke',
  'log.remove',
  'log.role',
  'log.rotate',
  'log.support_grant',
  'log.support_revoke',
  'log.trust',
  'log.ungrant',
  'log.wg_archive',
  'log.wg_create',
  'logs.release',
  'loki.claim',
  'loki.read',
  'mac_booking.assign',
  'mac_booking.book',
  'mac_booking.end',
  'mail.confirm',
  'mail.read',
  'mail.settings',
  'mail.use',
  'mail.write',
  'mailbox.use',
  'measuring_run.standstill',
  'measuring_run.standstill_over',
  'measuring_run.start',
  'measuring_run.stop',
  'measuring_setting.set',
  'milestone.cancel',
  'milestone.create',
  'milestone.edit',
  'milestone.item_add',
  'milestone.item_done',
  'milestone.item_remove',
  'milestone.item_undone',
  'milestone.pr_link',
  'milestone.pr_unlink',
  'milestone.state',
  'milestone.task_link',
  'milestone.task_unlink',
  'minted_handover.confirm',
  'minted_handover.put',
  'model.provider_outside_allowlist',
  'monitor.check_set',
  'monitor.delivered',
  'monitor.message',
  'monitor.mute',
  'monitor.notice',
  'monitor.orchestrator',
  'monitor.restart',
  'monitor.run',
  'monitor.state',
  'monitor.turn',
  'monitor.update',
  'monitor.wake',
  'notification.push_subscribe',
  'notification.push_unsubscribe',
  'notification.read',
  'operation.accepted',
  'operation.denied',
  'operation.duplicate',
  'operation.executing',
  'operation.expired',
  'operation.failed',
  'operation.received',
  'operation.rejected',
  'operation.succeeded',
  'ops.log_access',
  'ops_source.create',
  'ops_source.retire',
  'orchestration.claim',
  'orchestration.lead',
  'orchestration.pass',
  'orchestration.watch',
  'org.ai_value_settings',
  'org.merge_freeze',
  'org.merge_manager',
  'org.merge_manager_end',
  'org.merge_owner',
  'org.merge_rule',
  'org.pull_overview',
  'org.release_branches',
  'org.repair_owner',
  'org.task_handling',
  'org.unique_name',
  'outbox.rejected',
  'ping.delivered',
  'platform.device_certify',
  'platform.device_decertify',
  'platform.device_invite',
  'platform.org_operator_subscriptions',
  'platform.org_platform_access',
  'platform.platform_policy',
  'platform.role_grant',
  'platform.role_revoke',
  'platform.root',
  'platform.user_certify',
  'platform.user_decertify',
  'platform.user_invite',
  'platform_central.put',
  'platform_key.put',
  'platform_key.wraps',
  'pr.assignee',
  'pr.auto_fix',
  'pr.auto_fix_setting',
  'pr.auto_merge',
  'pr.auto_merge_setting',
  'pr.ci_start',
  'pr.conflict',
  'pr.involved',
  'pr.linked',
  'pr.merge_held',
  'pr.merge_release',
  'pr.merge_request',
  'pr.named',
  'pr.note',
  'pr.outcome',
  'pr.parity',
  'pr.person_act',
  'pr.release_approval',
  'pr.release_exception',
  'pr.release_review_run',
  'pr.rules_release',
  'pr.same',
  'pr.unattended',
  'pr.unlinked',
  'pr.workflow_run',
  'prompt.withdraw',
  'pull_ignore.add',
  'pull_ignore.remove',
  'read.agent.handover',
  'read.agent.me',
  'read.community',
  'read.community.messages',
  'read.community.moderators',
  'read.community.mutes',
  'read.community.requests',
  'read.deploy_target',
  'read.deploy_target.entries',
  'read.device.attachment.chunk',
  'read.device.central_secrets',
  'read.device.ci_starts',
  'read.device.context',
  'read.device.context.chunk',
  'read.device.core_local_ci',
  'read.device.core_pull',
  'read.device.core_repos',
  'read.device.core_reviews',
  'read.device.core_writer',
  'read.device.credential',
  'read.device.early_stop_rule',
  'read.device.fix_orders',
  'read.device.github_events',
  'read.device.github_identities',
  'read.device.github_identity',
  'read.device.github_mirror_checks',
  'read.device.github_mirror_ci_reports',
  'read.device.github_mirror_comments',
  'read.device.github_mirror_pull',
  'read.device.github_mirror_pulls',
  'read.device.github_mirror_reviews',
  'read.device.github_mirror_runs',
  'read.device.guest_links',
  'read.device.images',
  'read.device.launcher_orders',
  'read.device.logs',
  'read.device.mailboxes',
  'read.device.model_credential',
  'read.device.monitor.check',
  'read.device.monitor.run',
  'read.device.moved_target_rule',
  'read.device.notices',
  'read.device.orchestrator',
  'read.device.personal_rules',
  'read.device.platform_key',
  'read.device.platform_log',
  'read.device.pr_link',
  'read.device.pr_watch',
  'read.device.pull',
  'read.device.release_update',
  'read.device.repo_overview',
  'read.device.request',
  'read.device.state',
  'read.device.subscription',
  'read.device.subscription_addresses',
  'read.device.subscriptions',
  'read.device.task',
  'read.device.task.ci',
  'read.device.workgroup.audit',
  'read.device.workgroup.metrics',
  'read.device.workgroup.operations',
  'read.device.workgroup.tasks',
  'read.device.workgroup.usage',
  'read.device.wraps',
  'read.device_request',
  'read.direct_messages.conversations',
  'read.direct_messages.list',
  'read.direct_messages.message',
  'read.github_identity',
  'read.mailbox',
  'read.me',
  'read.me.agents',
  'read.me.approval_passkeys',
  'read.me.attention.organizations',
  'read.me.attention.summary',
  'read.me.audit',
  'read.me.bundles.recovery',
  'read.me.credential',
  'read.me.credentials',
  'read.me.devices',
  'read.me.github_identities',
  'read.me.host',
  'read.me.invitees',
  'read.me.mailboxes',
  'read.me.model_credentials',
  'read.me.open_steps',
  'read.me.orchestration',
  'read.me.orchestration_passes',
  'read.me.orchestrator',
  'read.me.passkeys',
  'read.me.personal_rules',
  'read.me.pr_involvement',
  'read.me.push_subscriptions',
  'read.me.quotas',
  'read.me.release_reviews',
  'read.me.step_confirmations',
  'read.me.subscriptions',
  'read.me.subscriptions.summary',
  'read.me.subscriptions.usage',
  'read.me.subscriptions.usage.hours',
  'read.me.tasks.counts',
  'read.me.telegram',
  'read.me.vault_confirmations',
  'read.milestone',
  'read.milestone.items',
  'read.milestone.prs',
  'read.milestone.tasks',
  'read.milestones',
  'read.modes',
  'read.monitoring.capacity',
  'read.monitoring.job',
  'read.monitoring.overview',
  'read.monitoring.runner_hours',
  'read.monitoring.runner_usage',
  'read.monitoring.series',
  'read.monitors',
  'read.notifications',
  'read.operation',
  'read.org',
  'read.org.access',
  'read.org.access_entries',
  'read.org.attention',
  'read.org.attention.summary',
  'read.org.audit',
  'read.org.audit.verify',
  'read.org.billing',
  'read.org.board',
  'read.org.board.backlog',
  'read.org.board.backlog.tasks',
  'read.org.board.column.cards',
  'read.org.board.lanes',
  'read.org.board.sprints',
  'read.org.board.velocity',
  'read.org.board.view',
  'read.org.catch_up',
  'read.org.costs',
  'read.org.costs.person',
  'read.org.costs.value',
  'read.org.costs.value.settings',
  'read.org.deploy_attention',
  'read.org.devices',
  'read.org.github',
  'read.org.github_entries',
  'read.org.invites',
  'read.org.issue_types',
  'read.org.kas',
  'read.org.log',
  'read.org.main_agents',
  'read.org.market_prices',
  'read.org.measuring_runs',
  'read.org.members_count',
  'read.org.merge_freeze',
  'read.org.merge_managers',
  'read.org.merge_owners',
  'read.org.merge_rules',
  'read.org.models',
  'read.org.people.agents',
  'read.org.person_act',
  'read.org.person_acts',
  'read.org.pr_intents',
  'read.org.pull',
  'read.org.pull_changes',
  'read.org.pull_ignores',
  'read.org.pull_merge_release',
  'read.org.pull_notes',
  'read.org.pull_open_all',
  'read.org.pull_open_counts',
  'read.org.pull_open_history',
  'read.org.pull_open_list',
  'read.org.pull_overview',
  'read.org.pull_record_findings',
  'read.org.pull_records',
  'read.org.pull_states',
  'read.org.pull_todos',
  'read.org.pulls',
  'read.org.pulls_auto_fix',
  'read.org.pulls_summary',
  'read.org.quotas',
  'read.org.release_branches',
  'read.org.release_reviews',
  'read.org.repairs',
  'read.org.repo_overview',
  'read.org.repo_watches',
  'read.org.resolutions',
  'read.org.rule',
  'read.org.rule.runs',
  'read.org.rule_catalog',
  'read.org.rules',
  'read.org.session_starts',
  'read.org.sprint',
  'read.org.sprint.burndown',
  'read.org.sprint.burnup',
  'read.org.sprint.health',
  'read.org.subscription_transfer',
  'read.org.subscription_transfers',
  'read.org.subscriptions',
  'read.org.support',
  'read.org.task_handling',
  'read.org.tasks',
  'read.org.tasks.counts',
  'read.org.tasks.counts.status',
  'read.org.topic.boards',
  'read.org.topic.created_resolved',
  'read.org.topic.cumulative_flow',
  'read.org.topic.key',
  'read.org.topic.move',
  'read.org.topic.timeline',
  'read.org.topic.types',
  'read.org.topic.work',
  'read.org.topics.work',
  'read.org.usage.cache',
  'read.org.usage.hours',
  'read.org.workflow',
  'read.org.workflow_run_request',
  'read.org.workflow_runs',
  'read.org.workflows',
  'read.personal_rules',
  'read.platform.alerts',
  'read.platform.build_rules',
  'read.platform.central',
  'read.platform.central_secrets',
  'read.platform.enrollments',
  'read.platform.fleet',
  'read.platform.fleet_device_series',
  'read.platform.fleet_series',
  'read.platform.github_budgets',
  'read.platform.github_capacity',
  'read.platform.github_capacity_breakdown',
  'read.platform.github_hooks',
  'read.platform.github_mirror',
  'read.platform.github_quota',
  'read.platform.github_quota_identities',
  'read.platform.images',
  'read.platform.invites',
  'read.platform.key',
  'read.platform.log',
  'read.platform.operations',
  'read.platform.ops_sources',
  'read.platform.ui_health',
  'read.platform.user',
  'read.platform.waiting',
  'read.push.key',
  'read.scope.events',
  'read.scope.removed_events',
  'read.session',
  'read.session.cache',
  'read.session.get_context',
  'read.session.get_metrics',
  'read.session.get_notifications',
  'read.session.get_operation',
  'read.session.get_subagent_result',
  'read.session.get_task',
  'read.session.get_task_messages',
  'read.session.get_usage',
  'read.session.get_whiteboard',
  'read.session.list_audit',
  'read.session.list_members',
  'read.session.list_operations',
  'read.session.list_tasks',
  'read.session.list_workgroup_operations',
  'read.session.list_workgroups',
  'read.session.orchestrator',
  'read.session.read_skill',
  'read.stream',
  'read.stream.browser',
  'read.stream.terminal',
  'read.subscription',
  'read.subscription.limits',
  'read.support.releases',
  'read.task',
  'read.task.charges',
  'read.task.charges.people',
  'read.task.ci_runs',
  'read.task.consumption',
  'read.task.consumption.sessions',
  'read.task.consumption.workvms',
  'read.task.contexts',
  'read.task.follow',
  'read.task.glance',
  'read.task.history',
  'read.task.links',
  'read.task.log',
  'read.task.log.chunk',
  'read.task.merge_release',
  'read.task.monitor',
  'read.task.offers',
  'read.task.operations',
  'read.task.people',
  'read.task.queue',
  'read.task.rule_runs',
  'read.task.sessions',
  'read.task.todos',
  'read.task.transitions',
  'read.task.watchers',
  'read.task.worklogs',
  'read.user.identity',
  'read.user.lookup',
  'read.vault.item',
  'read.vault.items',
  'read.whiteboard.history',
  'read.whiteboards',
  'read.workgroup',
  'read.workgroup.agent_profiles',
  'read.workgroup.attachment.chunk',
  'read.workgroup.auto_merge',
  'read.workgroup.charges',
  'read.workgroup.ci_starts',
  'read.workgroup.deploy_targets',
  'read.workgroup.device_candidates',
  'read.workgroup.hub_leads',
  'read.workgroup.logs',
  'read.workgroup.mac_booking',
  'read.workgroup.merge_conditions',
  'read.workgroup.merge_constraints',
  'read.workgroup.merge_grants',
  'read.workgroup.merge_orders',
  'read.workgroup.merge_requests',
  'read.workgroup.placement',
  'read.workgroup.pr_involvement',
  'read.workgroup.pr_link',
  'read.workgroup.pr_links',
  'read.workgroup.release_approvals',
  'read.workgroup.release_overview',
  'read.workgroup.tasks',
  'read.wraps',
  'relay_grant.put',
  'renewal_handover.confirm',
  'renewal_handover.put',
  'repo_watch.add',
  'repo_watch.remove',
  'request.refused',
  'request.write',
  'resolution.archive',
  'resolution.put',
  'resolution.unarchive',
  'rule.archive',
  'rule.put',
  'rule.switch',
  'run_stream.close',
  'run_stream.connect',
  'runner.alert',
  'runner.inbound_rejected',
  'runner.log_fork',
  'runner.log_rollback',
  'runner.operator_github_users',
  'runner.task_wiped',
  'session.agent_starting',
  'session.context_fact',
  'session.context_fallback',
  'session.context_refused',
  'session.context_restored',
  'session.context_saved',
  'session.continued',
  'session.control',
  'session.early_stop',
  'session.failed',
  'session.idle',
  'session.interrupted',
  'session.interruption_ended',
  'session.model_switched',
  'session.model_wake',
  'session.moved_target',
  'session.orchestrator',
  'session.pr_linked',
  'session.pr_missing',
  'session.pr_resealed',
  'session.prompt_delivering',
  'session.prompt_refused',
  'session.prompt_withdrawn',
  'session.recovered',
  'session.recovery_exhausted',
  'session.requested',
  'session.rest',
  'session.resuming',
  'session.sandbox_ready',
  'session.skills',
  'session.stopped',
  'session.stopped_early',
  'session.stopping',
  'session.suspended',
  'session.target_moved',
  'session.turn_checked',
  'session.urgency_held',
  'session.urgency_released',
  'session.vm_assigning',
  'session.vm_ready',
  'session.wake',
  'session.wake_undelivered',
  'session.working',
  'settings.put',
  'sprint.archive',
  'sprint.complete',
  'sprint.pad',
  'sprint.put',
  'sprint.start',
  'sprint.unarchive',
  'subscription.transfer_item',
  'subscription.transfer_start',
  'support.name',
  'support.people',
  'support.write',
  'task.agent_profile',
  'task.close',
  'task.create',
  'task.due',
  'task.fields',
  'task.follow_retry',
  'task.github_identity',
  'task.handling',
  'task.link',
  'task.mention',
  'task.merge_release',
  'task.mode_driver',
  'task.mode_off',
  'task.mode_on',
  'task.model',
  'task.model_consent',
  'task.moved',
  'task.offer',
  'task.offer_answer',
  'task.pin',
  'task.placement',
  'task.queue_wait',
  'task.rank',
  'task.standstill',
  'task.supervision',
  'task.todo_add',
  'task.todo_done',
  'task.todo_drop',
  'task.todo_reopen',
  'task.unlink',
  'task.unpin',
  'task.unwatch',
  'task.watch',
  'task.worklog',
  'task.worklog_void',
  'telegram.status',
  'terminal.close',
  'terminal.connect',
  'topic.keys_start',
  'topic.move_retry',
  'topic.types',
  'topic.workflow',
  'vault.confirm',
  'vault.decision',
  'vault.policy',
  'vault.put',
  'vault.revoke',
  'vault.send',
  'vault.ssh',
  'vault.telegram',
  'vault.use',
  'vault.vm',
  'vault.web_request',
  'vm.switch_requested',
  'vnc.close',
  'vnc.connect',
  'wg.placement',
  'whiteboard.notify',
  'workflow.archive',
  'workflow.put',
  'workflow.unarchive',
  'workgroup.agent_default',
  'workgroup.auto_merge',
  'workgroup.hub_leads',
  'workgroup.merge_constraints',
  'workgroup.merge_grant',
  'workgroup.merge_grant_revoke',
  'workgroup.merge_order',
  'workgroup.merge_order_end',
  'wrap.put',
];

/** The action groups (the part before the first dot), sorted. */
export const ACTION_GROUPS: readonly string[] = [
  ...new Set(AUDIT_ACTIONS.map((action) => action.split('.')[0]!)),
].sort();

/** Rows per page (the hub allows up to 200). */
export const AUDIT_PAGE = 100;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ACTION = /^[a-z_]+(?:\.[a-z_]+)*$/;
const MAX_ACTION = 96;

export const ID_FILTERS = ['actor', 'wg', 'task', 'session', 'on_behalf_of'] as const;
export type IdFilter = (typeof ID_FILTERS)[number];

export interface AuditFilters {
  readonly action: string | null;
  readonly actor: string | null;
  readonly wg: string | null;
  readonly task: string | null;
  readonly session: string | null;
  /** The person whose instruction an agent actor followed. */
  readonly on_behalf_of: string | null;
  /** Unix ms, inclusive bounds of the time filter. */
  readonly from: number | null;
  readonly to: number | null;
}

export const NO_FILTERS: AuditFilters = {
  action: null,
  actor: null,
  wg: null,
  task: null,
  session: null,
  on_behalf_of: null,
  from: null,
  to: null,
};

export const isUuid = (value: string): boolean => UUID.test(value);
export const isAction = (value: string): boolean => value.length <= MAX_ACTION && ACTION.test(value);

function time(text: string | null): number | null {
  if (text === null || text === '') return null;
  const at = Date.parse(text);
  return Number.isNaN(at) ? null : at;
}

/** The filters of a URL query (`URLSearchParams`); malformed values are dropped. */
export function parseFilters(query: { get(name: string): string | null }): AuditFilters {
  const id = (name: IdFilter): string | null => {
    const value = query.get(name);
    return value !== null && isUuid(value) ? value : null;
  };
  const action = query.get('action');
  return {
    action: action !== null && isAction(action) ? action : null,
    actor: id('actor'),
    wg: id('wg'),
    task: id('task'),
    session: id('session'),
    on_behalf_of: id('on_behalf_of'),
    from: time(query.get('from')),
    to: time(query.get('to')),
  };
}

/** The URL query of `filters` (only the set ones; times as UTC header times). */
export function filterQuery(filters: AuditFilters): string {
  const query = new URLSearchParams();
  if (filters.action !== null) query.set('action', filters.action);
  for (const name of ID_FILTERS) {
    const value = filters[name];
    if (value !== null) query.set(name, value);
  }
  if (filters.from !== null) query.set('from', formatTime(filters.from));
  if (filters.to !== null) query.set('to', formatTime(filters.to));
  return query.toString();
}

/** `GET /v1/orgs/{org}/audit` for a page with every filter (`before`: the cursor of the previous page), at most
 *  `limit` rows; `sort`: the newest or the oldest first (LISTS-VIEWS-DEVICES), absent for a hub that knows no order. */
export function auditTarget(
  org: string,
  filters: AuditFilters,
  before: string | null,
  limit = AUDIT_PAGE,
  sort?: HubView['sort'],
): string {
  const query = new URLSearchParams(filterQuery(filters));
  query.set('limit', String(limit));
  if (before !== null) query.set('before', before);
  if (sort !== undefined) query.set('sort', sort);
  return `/v1/orgs/${encodeURIComponent(org)}/audit?${query.toString()}`;
}

export type AuditDetail = Readonly<Record<string, string | number | boolean | null>>;

export interface AuditRow {
  readonly seq: number;
  readonly at: string;
  readonly actor_id: string | null;
  readonly actor_kind: string;
  readonly action: string;
  readonly result: string;
  readonly org_id: string | null;
  readonly wg_id: string | null;
  readonly task_id: string | null;
  readonly session_id: string | null;
  readonly device_id: string | null;
  readonly target_kind: string | null;
  readonly target_id: string | null;
  readonly detail: AuditDetail;
  readonly event_id: string | null;
  /** The agent whose request wrote the row (11-agent-access.md section 7); absent otherwise. */
  readonly agent_id?: string;
  /** The person whose instruction a `main_agent` / `subagent` actor followed (ADR-095 section 4); absent otherwise. */
  readonly on_behalf_of?: string;
}

const NULLABLE_TEXT = [
  'actor_id',
  'org_id',
  'wg_id',
  'task_id',
  'session_id',
  'device_id',
  'target_kind',
  'target_id',
  'event_id',
] as const;

const isDetailValue = (value: unknown): boolean =>
  value === null || ['string', 'number', 'boolean'].includes(typeof value);

export function isAuditRow(value: unknown): value is AuditRow {
  return (
    isRecord(value) &&
    Number.isSafeInteger(value.seq) &&
    typeof value.at === 'string' &&
    !Number.isNaN(Date.parse(value.at)) &&
    ['actor_kind', 'action', 'result'].every((field) => typeof value[field] === 'string') &&
    NULLABLE_TEXT.every((field) => value[field] === null || typeof value[field] === 'string') &&
    isRecord(value.detail) &&
    Object.values(value.detail).every(isDetailValue) &&
    (value.agent_id === undefined || typeof value.agent_id === 'string') &&
    (value.on_behalf_of === undefined || typeof value.on_behalf_of === 'string')
  );
}

/**
 * The agents of a page's actors as the hub sent them (session ID → `audit_agent`), not checked here: the audit view
 * checks an entry when it names an actor (`core/monitoring/actors.ts`, loaded with the view, not with the first load).
 */
export type AuditActors = Readonly<Record<string, unknown>>;

export interface AuditPage {
  readonly rows: readonly AuditRow[];
  readonly next: string | null;
  /** Session ID → the agent of an agent actor of the page (as sent; checked where it is used). */
  readonly actors: AuditActors;
}

/** A page of the audit list; a malformed body is `unavailable`, malformed rows are left out. */
export function parseAuditPage(body: unknown): AuditPage {
  if (!isRecord(body) || !Array.isArray(body.rows)) throw new HubError('unavailable', 200);
  const next = typeof body.next_before === 'string' ? body.next_before : null;
  const listed = isRecord(body.actors) ? Object.entries(body.actors) : [];
  const actors = Object.fromEntries(listed.filter(([id]) => isUuid(id)));
  return { rows: body.rows.filter(isAuditRow), next, actors };
}

export const ACCOUNT_AUDIT = '/v1/me/audit';

/** `GET /v1/me/audit` (the user's account audit, 11-agent-access.md section 7) for a page; `view`: the parameters of the
 *  view of the list page (`core/lists/view.ts`). */
export function accountAuditTarget(
  before: string | null,
  limit = AUDIT_PAGE,
  view: Readonly<Record<string, string>> = {},
): string {
  const query = new URLSearchParams({ limit: String(limit), ...view });
  if (before !== null) query.set('before', before);
  return `${ACCOUNT_AUDIT}?${query.toString()}`;
}

export interface Checkpoint {
  readonly hub_key_id: string;
  readonly seq: number;
  readonly hash: string;
  readonly published_at: string;
}

/**
 * What the hub's job `audit.verify` verified and stored (ADR-1191): the last verified row and the time of the job's
 * newest step (`at` null before its first step), the rows of the head not verified yet, the first row found that does
 * not verify, and the newest complete re-check (`swept`).
 * A re-check starts at row 1, or at the signed anchor's row once the audit has one (`VerifyResult.anchor`, ADR-063
 * section 6); the stored one may have started before the anchor was set.
 */
export interface StoredVerification {
  readonly verified: { readonly seq: number; readonly hash: string; readonly at: string | null };
  readonly unverified: number;
  readonly brokenSeq: number | null;
  readonly swept: { readonly startedAt: string; readonly seq: number } | null;
}

/** The hub's statement about the chain (`state` of the answer, ADR-1191), shown as it comes. */
export const VERIFY_STATES = ['intact', 'pending', 'broken', 'broken_row'] as const;
export type VerifyState = (typeof VERIFY_STATES)[number];

export interface VerifyResult {
  readonly ok: boolean;
  /** Null when the hub sent none (a hub before ADR-1191). */
  readonly state: VerifyState | null;
  readonly head: { readonly seq: number; readonly hash: string };
  readonly checkpoint: Checkpoint | null;
  /** Null when the hub sent no stored verification (a hub before ADR-1191). */
  readonly stored: StoredVerification | null;
  /**
   * How the hub proves the chain (`proof`): `full` from row 1, `from_anchor` from the signed anchor on (ADR-063
   * section 6); null when the hub sent none (a hub before the anchor).
   */
  readonly proof: VerifyProof | null;
  /** The signed anchor the hub proves the chain from; present exactly when `proof` is `from_anchor`. */
  readonly anchor: AuditAnchor | null;
}

export const VERIFY_PROOFS = ['full', 'from_anchor'] as const;
export type VerifyProof = (typeof VERIFY_PROOFS)[number];

/**
 * The signed anchor of the audit as the hub sends it (`anchor_json`, ADR-063 section 6): its row (`seq`, `hash`), the
 * key and time it was signed with, and the number and range of the rows its removal took.
 */
export interface AuditAnchor {
  readonly hub_key_id: string;
  readonly seq: number;
  readonly hash: string;
  readonly published_at: string;
  readonly removed: number;
  readonly removed_first: number;
  readonly removed_last: number;
}

const isPosition = (value: unknown): value is { seq: number; hash: string } =>
  isRecord(value) && Number.isSafeInteger(value.seq) && typeof value.hash === 'string';

const isCheckpoint = (value: unknown): value is Checkpoint =>
  isPosition(value) &&
  typeof (value as Record<string, unknown>).hub_key_id === 'string' &&
  typeof (value as Record<string, unknown>).published_at === 'string';

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/** The stored verification of the answer; null without one, `unavailable` when it is malformed. */
function parseStored(body: Record<string, unknown>): StoredVerification | null {
  if (body.verified === undefined) return null;
  const { verified, swept } = body;
  if (
    !isPosition(verified) ||
    ((verified as Record<string, unknown>).at !== null &&
      typeof (verified as Record<string, unknown>).at !== 'string') ||
    !isCount(body.unverified) ||
    (body.broken_seq !== null && !isCount(body.broken_seq)) ||
    (swept !== null && !(isRecord(swept) && typeof swept.started_at === 'string' && isCount(swept.seq)))
  ) {
    throw new HubError('unavailable', 200);
  }
  return {
    verified: { seq: verified.seq, hash: verified.hash, at: (verified as Record<string, unknown>).at as string | null },
    unverified: body.unverified,
    brokenSeq: body.broken_seq as number | null,
    swept: swept === null ? null : { startedAt: swept.started_at as string, seq: swept.seq as number },
  };
}

/**
 * The proof and anchor of the answer; `unavailable` for an unknown `proof`, a `from_anchor` without a well-formed
 * anchor, or an anchor next to another `proof`.
 */
function parseProof(body: Record<string, unknown>): { proof: VerifyProof | null; anchor: AuditAnchor | null } {
  const { proof, anchor } = body;
  if (proof === undefined && (anchor === undefined || anchor === null)) return { proof: null, anchor: null };
  if (proof === 'full' && anchor === null) return { proof: 'full', anchor: null };
  if (
    proof !== 'from_anchor' ||
    !isPosition(anchor) ||
    !isCount(anchor.seq) ||
    typeof (anchor as Record<string, unknown>).hub_key_id !== 'string' ||
    typeof (anchor as Record<string, unknown>).published_at !== 'string' ||
    !isCount((anchor as Record<string, unknown>).removed) ||
    !isCount((anchor as Record<string, unknown>).removed_first) ||
    !isCount((anchor as Record<string, unknown>).removed_last)
  ) {
    throw new HubError('unavailable', 200);
  }
  const fields = anchor as Record<string, unknown>;
  return {
    proof: 'from_anchor',
    anchor: {
      hub_key_id: fields.hub_key_id as string,
      seq: anchor.seq,
      hash: anchor.hash,
      published_at: fields.published_at as string,
      removed: fields.removed as number,
      removed_first: fields.removed_first as number,
      removed_last: fields.removed_last as number,
    },
  };
}

/**
 * The body of `GET /v1/orgs/{org}/audit/verify`; a malformed one is `unavailable`, and so is a `broken_row` without
 * the row (`broken_seq`), so a page never shows a broken row without its number.
 */
export function parseVerify(body: unknown): VerifyResult {
  if (!isRecord(body) || typeof body.ok !== 'boolean' || !isPosition(body.head)) {
    throw new HubError('unavailable', 200);
  }
  const point = body.checkpoint;
  if (point !== null && !isCheckpoint(point)) throw new HubError('unavailable', 200);
  const checkpoint =
    point === null
      ? null
      : { hub_key_id: point.hub_key_id, seq: point.seq, hash: point.hash, published_at: point.published_at };
  const state = body.state;
  if (state !== undefined && !VERIFY_STATES.includes(state as VerifyState)) throw new HubError('unavailable', 200);
  const stored = parseStored(body);
  if (state === 'broken_row' && (stored === null || stored.brokenSeq === null)) throw new HubError('unavailable', 200);
  return {
    ok: body.ok,
    state: state === undefined ? null : (state as VerifyState),
    head: { seq: body.head.seq, hash: body.head.hash },
    checkpoint,
    stored,
    ...parseProof(body),
  };
}

/** Where the referenced event of a row is shown: the session detail, else the task page; null without one. */
export function eventLink(org: string, row: AuditRow): string | null {
  if (row.event_id === null) return null;
  if (row.session_id !== null) return `/o/${org}/s/${row.session_id}`;
  if (row.task_id !== null) return `/o/${org}/t/${row.task_id}`;
  return null;
}

/** Names the client can decrypt (verified profiles of the org, device labels, task titles); null where unknown. */
export interface AuditNames {
  readonly member: (id: string) => string | null;
  readonly device: (id: string) => string | null;
}

/** The display name of the row's actor (users and devices of the org), null when not known. */
export function actorName(row: AuditRow, names: AuditNames): string | null {
  if (row.actor_id === null) return null;
  if (row.actor_kind === 'user') return names.member(row.actor_id);
  if (row.actor_kind === 'device') return names.device(row.actor_id);
  return null;
}

/**
 * The agent marker of a row written by an agent request (06-web.md section 8.3): `undefined` for a row without agent,
 * else the agent's name when it is one of the user's own agents (`agentName`), null otherwise ("by agent").
 */
export function agentMarker(row: AuditRow, agentName: (id: string) => string | null): string | null | undefined {
  return row.agent_id === undefined ? undefined : agentName(row.agent_id);
}

/** The decrypted name of the row's target (a user or a device), null when not known or of another kind. */
export function targetName(row: AuditRow, names: AuditNames): string | null {
  if (row.target_id === null) return null;
  if (row.target_kind === 'user') return names.member(row.target_id);
  if (row.target_kind === 'device') return names.device(row.target_id);
  return null;
}
