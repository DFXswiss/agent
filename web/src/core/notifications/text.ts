// Texts and targets of notifications (06-web.md section 6.2). A notification row is content-free (kind, org,
// workgroup, task and the hub's `detail` and `target`, rule E-58: the hub splits the row's reference once,
// `agent_hub/notifications/view.py`); the client builds the sentence from the kind, the detail and the names it
// decrypted itself, and maps the target to its route:
//
// | kind | text | `detail` |
// |---|---|---|
// | `whiteboard.entry` | "New whiteboard entry in organization X" / "… in workgroup X" / "… in task Y" | `{entry}` |
// | `task.idle` | "Task Y is waiting for you" | `{}` |
// | `task.failed` | "Task Y failed" | `{}` |
// | `task.attention` | "Task Y needs your decision: <reason>" / "Task Y is stuck: <reason>" (KOR-39); reason
//   `assigned`: "Task Y was assigned to you and waits for your answer" (ADR-351) | `{category, reason, occasion}` |
// | `task.reply` | "New message in task Y" / "Task Y was completed", on a task captured for another person (ADR-351)
//   | `{completed, entry?}` |
// | `prompt.waiting_for_device` | "Your instruction in task Y waits for the device of its session" (ADR-083 section 3)
//   | `{prompt}` |
// | `invite.accepted` | "Z accepted the invitation to X" | `{subject}` |
// | `rotation.required` | "Access in X is being updated" (neutral; the hub no longer creates it, ADR-058) | `{}` |
// | `org.admitted` | "Z admitted you to X" (ADR-060) | `{admin}` |
// | `operator.request` | "Organization <id> needs credit" / "… waits for access to the platform's computers" (to
//   operators, no org, ADR-079) | `{reason, org}` |
// | `device.needed` | "Workgroup X in Y needs a computer – assign one" (to admins, ADR-079) | `{wg}` |
// | `agent.account_change` | "Agent A removed a passkey" (replaced the recovery code, disconnected an agent, …; no org;
//   `agent_paired_remote` (ADR-067): a pairing from another computer was confirmed, named by the new agent, the
//   target; `passkey_added`: "A passkey was added to your account", written for a browser session too, no agent) |
//   `{action, agent, target}` |
// | `model.switched` | "Task Y: model switched from A to B because A is used up until 14:05" (ADR-081 section 5;
//   without a detail: "Task Y: model switched") | `{from, to, until}` |
// | `support.release` | "Workgroup X in Y was released to DFX support (read)" / "… (read and write)" / "The release of
//   workgroup X in Y to DFX support was revoked" (ADR-096) | `{change}` |
// | `support.access` | "Support <Name> opened workgroup X in Y for the first time" (the person named from
//   `GET /v1/orgs/{org}/support`) | `{person}` |
// | `support.people` | "A person joined DFX support …" / "A person left DFX support …" | `{change, user}` |
// | `subscription.attention` | "A subscription needs a login – log in now" (no org, 2026-12-01), with the reason why the
//   platform does not log it in itself: a check for humans, or its own logins failed; cause `address_unknown`: "A
//   subscription is missing from your lists until its e-mail address is known – log it in now" (ADR-1892 section 6e)
//   | `{blocker, subscription, cause}`; several of an organization: "Several subscriptions …" | `{several}` |
// | `monitor.alert` | "The monitor of task Y is degraded: …" / "… has reported no run for a while" / "… was paused: too
//   many wake-ups …" / "… was paused: the daily cost cap …" / "… runs again" (ADR-940 section 7; without a known event:
//   "The monitor of task Y reports") | `{event}` |
// | `host.waiting` | "A session of task Y wants your laptop – switch the laptop bridge on" (ADR-904 stage S4b) |
//   `{operation}` |
// | `message.direct` | "New message from Z in X" (ADR-1050 C5; the target is the conversation with Z) | `{from, message}` |
// | `pr.conflict_unfixable` | "Task Y: a merge conflict could not be fixed automatically: <reason> – its pull requests
//   show the next step" (ADR-1088 section 8; without a known reason the sentence without it) | `{order_id, pull_id,
//   reason}` |
// | `model.access_none` | "No subscription of X is usable until 21:40 – sessions on them wait" (to its admins, once per
//   outage; without a known release: "… for an unknown time") | `{until}` |
// | `deploy.attention` | "A production deploy in workgroup X waits for your approval" (ADR-849 section 7; the target is
//   the approval page `/deploy/<target>/<request ID>`) | `{target, request}` |
// | `workgroup.merge_constraints` | "The hub merges nothing for workgroup X in Y: the merge rules of its newest settings
//   are not published – publish them on its settings page" / "… are disputed – save its settings again" (ADR-1316 D-7,
//   to the admins; the target is that page; without a known cause the sentence without it) | `{cause, scope_seq}` |
// | `measuring.standstill` | "A measuring run of X makes no progress – its page says since when and why" (ADR-2852; the
//   target is the page of the measuring runs) | `{run}` |
// | `measuring.standstill_over` | "The standstill of a measuring run of X is over – its page shows how it goes on" (the
//   same target) | `{run}` |
// | the kinds of the hub's registry of notification kinds (`task.assigned`, `task.status`, `task.changed`,
//   `task.mentioned`, `task.due`, `sprint.state`, `pr.conflict_unfixable`; ADR-906 section 9; `branch.red`,
//   `branch.green`, whose target is the page of the repository's branches; ADR-4979) | the sentence of the kind's entry
//   in `core/notifications/work-kinds.ts`, the extension point a later package adds its kind to | |
//
// A detail of a row the hub could not split is null: the text falls back to the kind's generic sentence. Names that
// are not (yet) decrypted are replaced by neutral fallbacks, never by IDs of confidential objects; unknown kinds get a
// generic text. The names come from verified events only (`core/tasks/directory.ts`): `org.profile`, `wg.profile`,
// `member.profile`, `device.profile` and the task's `task.meta`; an agent's name from the user's own sealed agent
// labels (`core/agents/list.ts`).
import '../i18n/lazy/notifications';
import { isRecord } from '../registry';
import { reasonKey } from '../attention/view';
import { selectDirectory, selectTitle } from '../tasks/directory';
import { keyedTitle } from '../work/label';
import { agentName } from '../store/slices/agents';
import { newestByRef } from '../tasks/org-events';
import { MILESTONE_PROFILE, SPRINT_PROFILE } from '../work/kinds';
import {
  ACCOUNT_KIND,
  detailText,
  MILESTONE_KINDS,
  OPERATOR_KIND,
  type NotificationRow,
  SUBSCRIPTION_KIND,
} from '../store/slices/notifications';
import { ASSIGNED } from '../store/slices/attention';
import type { StoreState } from '../store/store';
import { isWorkKind, WORK_KINDS } from './work-kinds';
import { boardPath } from '../whiteboards/location';
import { approvalPath } from '../deploy/attention';
import { DIRECT_MESSAGES, ORG_SUBSCRIPTIONS_ROUTE, workManagementOn } from '../work/features';

export interface Names {
  readonly org: string | null;
  readonly wg: string | null;
  readonly task: string | null;
  /** The subject of `invite.accepted` (a member's display name or a device's label) or the admitting admin of
   *  `org.admitted`. */
  readonly subject: string | null;
  /** The name of the agent of an `agent.account_change`. */
  readonly agent: string | null;
  /** The sealed title of the milestone of a `milestone.*` row (ADR-1049 section 4), null while it is not read; absent
   *  for every other kind. */
  readonly milestone?: string | null;
  /** The person who made the change of a kind of the registry (`detail.by`, `core/notifications/work-kinds.ts`), null
   *  while the name is not read; absent for every other kind and where no person made it. */
  readonly by?: string | null;
  /** The sealed name of the sprint of a `sprint.state` row, null while it is not read or cannot be opened. */
  readonly sprint?: string | null;
  /** True for a kind of the registry that is new with work management while the hub has it off: the row is said as an
   *  unknown kind, as before the package (`work-kinds.ts` `offToo`); absent otherwise. */
  readonly off?: boolean;
}

/** The account-changing actions of an agent the hub reports (`agents/notify.py`). */
export const AGENT_ACTIONS = [
  'passkey_removed',
  'recovery_replaced',
  'recovery_finished',
  'agent_revoked',
  'role_changed',
  'credential_changed',
  'bundle_replaced',
  'invite_created',
  'device_request',
  'agent_paired_remote',
  'passkey_added',
  'agent_act',
];

/** Action, acting agent and target of an `agent.account_change` row (its detail; '' for what the hub did not send). */
export function agentChange(row: Pick<NotificationRow, 'detail'>): { action: string; agent: string; target: string } {
  return { action: detailText(row, 'action'), agent: detailText(row, 'agent'), target: detailText(row, 'target') };
}

export interface Message {
  /** Message key of the `notifications` catalog. */
  readonly key: string;
  readonly params: Readonly<Record<string, string>>;
  /** Message key of a further text the UI translates into the parameter `reason` (`task.attention`). */
  readonly reason?: string;
  /** The access kinds of a `model.switched` the UI names as `from` and `to`, and the release it formats as `time`. */
  readonly switched?: ModelSwitched;
  /** Unix ms of the release a `model.access_none` names, which the UI formats as `time`. */
  readonly until?: number;
  /** Message keys of the changed fields of a `task.changed` or the causes of a red branch, which the UI translates and
   *  joins as `fields`. */
  readonly fields?: readonly string[];
}

/** No subscription of the organization is usable until the release, or for an unknown time (to its admins, once per
 *  outage); the hub's detail is `{until}` (null when unknown) and its target the organization's home. */
export const ACCESS_NONE_KIND = 'model.access_none';

/** An open deploy request waits for the recipient's approval (ADR-849 section 7); the hub's detail is
 *  `{target, request}` and its target the approval page (`deploy`). */
export const DEPLOY_ATTENTION_KIND = 'deploy.attention';

/** The hub cannot merge for a workgroup, because it keeps no current merge rules of its newest settings (ADR-1316 D-7);
 *  the hub's detail is `{cause, scope_seq}` and its target the workgroup's settings, where the page offers the repair. */
export const MERGE_CONSTRAINTS_KIND = 'workgroup.merge_constraints';

/** The causes of a `workgroup.merge_constraints` (`agent_hub.notifications.view.CONSTRAINTS_RE`). */
export const CONSTRAINTS_CAUSES = ['stale', 'disputed'];

/** A measuring run under way stands still, and its standstill is over (ADR-2852); the hub's detail is `{run}` and its
 *  target the page of the runs (`measuring`). */
export const MEASURING_STANDSTILL_KIND = 'measuring.standstill';
export const MEASURING_STANDSTILL_OVER_KIND = 'measuring.standstill_over';

/** The release a `model.access_none` row names (its detail), null without one. */
export function accessNoneUntil(row: Pick<NotificationRow, 'detail'>): number | null {
  const at = Date.parse(detailText(row, 'until'));
  return Number.isFinite(at) ? at : null;
}

/** What a `subscription.attention` says per blocker of its detail: why the platform does not log it in itself. */
const SUBSCRIPTION_TEXTS: Readonly<Record<string, string>> = { human_check: 'check', login_failed: 'failed' };

/** The access kinds a switch names: those of `model_access` and `operator` (an operator subscription, ADR-081). */
export const SWITCH_ACCESSES = ['subscription', 'operator', 'api_key', 'platform'];

export interface ModelSwitched {
  readonly from: string;
  readonly to: string;
  /** Unix ms of the release of the used-up access, null without one. */
  readonly until: number | null;
}

/** From, to and release of a `model.switched` row (its detail); null without one. */
export function switchedOf(row: Pick<NotificationRow, 'detail'>): ModelSwitched | null {
  const from = detailText(row, 'from');
  const to = detailText(row, 'to');
  if (!SWITCH_ACCESSES.includes(from) || !SWITCH_ACCESSES.includes(to)) return null;
  const until = detailText(row, 'until');
  if (until === '') return { from, to, until: null };
  const at = Date.parse(until);
  return Number.isFinite(at) ? { from, to, until: at } : null;
}

/** The changes of a `support.release` row (ADR-096). */
export const RELEASE_CHANGES = ['read', 'write', 'revoke'];

/** The change of a `support.people` row, null without one. */
export function peopleChange(row: Pick<NotificationRow, 'detail'>): 'joined' | 'left' | null {
  const change = detailText(row, 'change');
  return change === 'joined' || change === 'left' ? change : null;
}

/** An answer or follow-up question on a task captured for another person, or its completion (ADR-351). */
export const REPLY_KIND = 'task.reply';

/** The organization's skill source could not be used for a session start (ADR-433 section 5); the hub's detail is
 *  `{setting, error}` and its target `org_skills` (the page "Organization skills" of that organization). */
export const SKILLS_KIND = 'skills.failed';

/** A brake of a monitor, a stale monitor or its recovery (ADR-940 section 7); the hub's detail is `{event}` and its
 *  target the task. */
export const MONITOR_KIND = 'monitor.alert';

/** The events of a `monitor.alert` (`agent_hub.notifications.view.MONITOR_EVENTS`). */
export const MONITOR_EVENTS = ['degraded', 'stale', 'wake_cap', 'cost_cap', 'recovered'];

/** A session waits for the owner's laptop bridge (ADR-904 stage S4b); the hub's detail is `{operation}` and its target
 *  the task. */
export const HOST_WAITING_KIND = 'host.waiting';

/** A direct message from another member of the organization (ADR-1050 C5); the hub's detail is `{from, message}`. */
export const DIRECT_KIND = 'message.direct';

/** The hub could not order the fix of a merge conflict (ADR-1088 section 8, feature `auto_fix_conflicts`); the hub's
 *  detail is `{order_id, pull_id, reason}`. */
export const CONFLICT_UNFIXABLE_KIND = 'pr.conflict_unfixable';

/** The reasons of an `operator.request` (ADR-079 section 4). */
export const OPERATOR_REASONS = ['credit_exhausted', 'platform_access_required'];

/** Category and reason of a `task.attention` row (its detail); null without one. */
export function attentionOf(
  row: Pick<NotificationRow, 'detail'>,
): { category: 'needs_decision' | 'blocked'; reason: string } | null {
  const category = detailText(row, 'category');
  const reason = detailText(row, 'reason');
  if ((category !== 'needs_decision' && category !== 'blocked') || reason === '') return null;
  return { category, reason };
}

/** The sentence of a notification: message key and parameters, missing names replaced by `fallback`. */
export function notificationMessage(row: NotificationRow, names: Names, fallback: Names): Message {
  const org = names.org ?? fallback.org!;
  const wg = names.wg ?? fallback.wg!;
  const task = names.task ?? fallback.task!;
  const subject = names.subject ?? fallback.subject!;
  switch (row.kind) {
    case ACCOUNT_KIND: {
      const { action } = agentChange(row);
      const agent = names.agent ?? fallback.agent!;
      const known = AGENT_ACTIONS.includes(action) ? action : 'unknown';
      return { key: `notifications.text.agent.${known}`, params: { agent } };
    }
    case 'whiteboard.entry': {
      // the level is the hub's (its board target, rule E-58); the client derives none from the row's IDs
      const level = row.target.kind === 'board' ? row.target.level : undefined;
      if (level === 'task') return { key: 'notifications.text.whiteboard.task', params: { task, org } };
      if (level === 'workgroup') return { key: 'notifications.text.whiteboard.workgroup', params: { wg, org } };
      return { key: 'notifications.text.whiteboard.org', params: { org } };
    }
    case 'task.idle':
      return { key: 'notifications.text.task.idle', params: { task, org } };
    case 'task.failed':
      return { key: 'notifications.text.task.failed', params: { task, org } };
    case 'task.attention': {
      const attention = attentionOf(row);
      if (attention === null) return { key: 'notifications.text.task.attention', params: { task, org } };
      if (attention.reason === ASSIGNED) return { key: 'notifications.text.task.assigned', params: { task, org } };
      return {
        key: `notifications.text.task.attention.${attention.category}`,
        params: { task, org },
        reason: reasonKey(attention.category, attention.reason),
      };
    }
    case 'prompt.waiting_for_device':
      return { key: 'notifications.text.prompt.waiting_for_device', params: { task, org } };
    case HOST_WAITING_KIND:
      return { key: 'notifications.text.host.waiting', params: { task, org } };
    case REPLY_KIND:
      return {
        key:
          row.detail?.completed === true ? 'notifications.text.task.reply.completed' : 'notifications.text.task.reply',
        params: { task, org },
      };
    case 'invite.accepted':
      return { key: 'notifications.text.invite.accepted', params: { subject, org } };
    case 'rotation.required':
      return { key: 'notifications.text.rotation.required', params: { org } };
    case 'org.admitted':
      return { key: 'notifications.text.org.admitted', params: { subject, org } };
    case OPERATOR_KIND: {
      // the operator is no member of the organization: it is named by its ID (the detail's `org`)
      const reason = detailText(row, 'reason');
      const known = OPERATOR_REASONS.includes(reason) ? reason : 'unknown';
      return { key: `notifications.text.operator.${known}`, params: { org: detailText(row, 'org') } };
    }
    case 'device.needed':
      return { key: 'notifications.text.device.needed', params: { wg, org } };
    case SKILLS_KIND:
      return { key: 'notifications.text.skills.failed', params: { task, org, error: detailText(row, 'error') } };
    case 'support.release': {
      const change = detailText(row, 'change');
      const known = RELEASE_CHANGES.includes(change) ? change : 'unknown';
      return { key: `notifications.text.support.release.${known}`, params: { wg, org } };
    }
    case 'support.access':
      return { key: 'notifications.text.support.access', params: { subject, wg, org } };
    case DIRECT_KIND:
      return { key: 'notifications.text.message.direct', params: { subject, org } };
    case 'support.people':
      return { key: `notifications.text.support.people.${peopleChange(row) ?? 'unknown'}`, params: { org } };
    case SUBSCRIPTION_KIND: {
      // a record without an address is in no list: the sentence says why one is missing, its link opens the login
      if (detailText(row, 'cause') === 'address_unknown')
        return { key: 'notifications.text.subscription.address', params: {} };
      if (detailText(row, 'several') !== '') return { key: 'notifications.text.subscription.several', params: {} };
      const text = SUBSCRIPTION_TEXTS[detailText(row, 'blocker')] ?? 'login';
      return { key: `notifications.text.subscription.${text}`, params: {} };
    }
    case 'model.switched': {
      const switched = switchedOf(row);
      if (switched === null) return { key: 'notifications.text.model.switched', params: { task, org } };
      const key =
        switched.until === null ? 'notifications.text.model.switched.to' : 'notifications.text.model.switched.until';
      return { key, params: { task, org }, switched };
    }
    case DEPLOY_ATTENTION_KIND:
      return { key: 'notifications.text.deploy.attention', params: { org, wg } };
    case MERGE_CONSTRAINTS_KIND: {
      const cause = detailText(row, 'cause');
      const known = CONSTRAINTS_CAUSES.includes(cause) ? cause : 'unknown';
      return { key: `notifications.text.workgroup.merge_constraints.${known}`, params: { wg, org } };
    }
    case MEASURING_STANDSTILL_KIND:
      return { key: 'notifications.text.measuring.standstill', params: { org } };
    case MEASURING_STANDSTILL_OVER_KIND:
      return { key: 'notifications.text.measuring.standstill_over', params: { org } };
    case ACCESS_NONE_KIND: {
      const until = accessNoneUntil(row);
      if (until === null) return { key: 'notifications.text.model.access_none', params: { org } };
      return { key: 'notifications.text.model.access_none.until', params: { org }, until };
    }
    case MONITOR_KIND: {
      const event = detailText(row, 'event');
      const known = MONITOR_EVENTS.includes(event) ? event : 'unknown';
      return { key: `notifications.text.monitor.${known}`, params: { task, org } };
    }
    case 'milestone.at_risk':
    case 'milestone.overdue':
    case 'milestone.reached': {
      // the sentence of the kind with the milestone's sealed title; while it is not read, the sentence without it
      const key = `milestones.notification.${row.kind.slice('milestone.'.length)}`;
      const title = names.milestone ?? null;
      return title === null ? { key: `${key}.unnamed`, params: { org } } : { key, params: { title, org } };
    }
    default:
      // a kind of the hub's registry (ADR-906 section 9): its entry's sentence (`work-kinds.ts`, the extension point);
      // a kind new with work management while the hub has it off: the unknown kind's sentence, as before
      if (isWorkKind(row.kind) && names.off !== true) return WORK_KINDS[row.kind]!.message(row, names, fallback);
      return { key: 'notifications.text.unknown', params: { org } };
  }
}

/**
 * The organization a click makes active before it navigates, or null: the hub's target `org_skills` is the page
 * "Organization skills" (`/o/:org/skills`), whose section shows the active organization, so it names the organization
 * to make active first (ADR-433 section 6) - for an admin of several, never another organization's source.
 */
export function notificationOrg(row: NotificationRow, member = true): string | null {
  return row.target.kind === 'org_skills' && member ? (row.target.org ?? null) : null;
}

/**
 * The hub feature (ADR-906 section 11) whose route a row's target is, null for a target of no feature: the
 * conversation of a `message.direct` (`messages`) is a route of `direct_messages`, the list of an organization's
 * subscriptions one of `org_subscriptions`. While the hub has that feature off the route does not exist, so the row is
 * shown without a way there (a click only marks it read, `useOpen`).
 */
export function targetFeature(row: Pick<NotificationRow, 'target'>): string | null {
  const { kind, org } = row.target;
  if (kind === 'subscriptions' && org !== undefined) return ORG_SUBSCRIPTIONS_ROUTE.feature;
  return kind === 'messages' ? DIRECT_MESSAGES : null;
}

/**
 * Where a click leads (06-web.md section 6.2: "click marks read and navigates"): the route of the hub's `target`.
 * `member`: the user is a member of the row's organization, as the client verified it from the signed log – a support
 * person, who is told of releases of organizations it does not belong to, opens the support area instead; this check of
 * the viewer stays in the client (zero trust, the hub does not take it over).
 */
export function notificationTarget(row: NotificationRow, member = true): string {
  if (!member && row.org_id !== null && row.kind.startsWith('support.')) return '/support';
  const { target } = row;
  const id = (name: 'org' | 'wg' | 'task' | 'subscription' | 'milestone') => encodeURIComponent(target[name]!);
  switch (target.kind) {
    case 'subscriptions':
      // several of an organization: the list of those that wait for a person, each with its reason and since when
      if (target.org !== undefined) return '/subscriptions/orgs';
      // one click opens the subscription's login (and with it a new check for humans) on the list of the subscriptions
      return target.subscription === undefined ? '/subscriptions' : `/subscriptions/all?login=${id('subscription')}`;
    case 'settings':
      return '/settings';
    case 'org_skills':
      // the skill source is set on the page "Organization skills" of that organization (ADR-433 section 6, ADR-642); no
      // quote inside the template, so the one-place check reads the path (web/tests/ui/one-place.test.tsx)
      return `/o/${encodeURIComponent(target.org!)}/skills`;
    case 'board':
      return boardPath({ level: target.level!, org: target.org!, wg: target.wg ?? null, task: target.task ?? null });
    case 'task':
      return `/o/${id('org')}/t/${id('task')}`;
    case 'members':
    case 'devices':
    case 'workgroups':
      return `/o/${id('org')}/${target.kind}`;
    case 'workgroup_settings':
      return `/o/${id('org')}/w/${id('wg')}/settings`;
    case 'messages':
      // the conversation with the sender (ADR-1050 C5); no quote inside the template, so the one-place check reads the
      // path (web/tests/ui/one-place.test.tsx)
      return `/o/${encodeURIComponent(target.org!)}/messages/${encodeURIComponent(target.with!)}`;
    case 'milestone':
      // the page of the milestone (ADR-1049 section 9)
      return `/o/${id('org')}/milestones/${id('milestone')}`;
    case 'deploy':
      // the approval page of the open deploy request (ADR-849 section 7)
      return approvalPath(target.deploy_target!, target.request!);
    case 'measuring':
      // the page of the measuring runs (ADR-2852); no quote inside the template, so the one-place check reads the path
      return `/o/${encodeURIComponent(target.org!)}/repos/measuring`;
    case 'repo_branches': {
      // everything behind the red branches of a repository (ADR-4979); no quote inside the template, as above
      const repo = `${encodeURIComponent(target.owner!)}/${encodeURIComponent(target.name!)}`;
      return `/o/${encodeURIComponent(target.org!)}/repos/${repo}/branches`;
    }
    default:
      return `/o/${id('org')}`;
  }
}

/** The label of a device from its newest verified `device.profile` in the org scope. */
function deviceLabel(state: StoreState, org: string, device: string): string | null {
  const scope = state.events[org];
  if (scope === undefined) return null;
  let label: string | null = null;
  let seq = -1;
  for (const entry of scope.entries.values()) {
    const header = entry.header;
    if (entry.status !== 'verified' || header!.kind !== 'device.profile' || header!.ref !== device) continue;
    if (entry.scopeSeq > seq && isRecord(entry.body) && typeof entry.body.label === 'string') {
      label = entry.body.label;
      seq = entry.scopeSeq;
    }
  }
  return label;
}

/** Nested caches, one level per slice the names depend on, then the row. */
type Level = WeakMap<object, Level | Names>;
const named: Level = new WeakMap();

/**
 * The decrypted names a notification refers to (null where not read yet or not readable); the same object while the
 * `events`, `agents` and `support` slices, the task rows, the hub's configuration (the switch of work management), the
 * organizations' logs (who can open the sealed names) and the row are unchanged (a stable selector for `useStore`).
 */
export function notificationNames(state: StoreState, row: NotificationRow): Names {
  const path: object[] = [state.events, state.agents, state.support, state.tasks.tasks, state.config, state.orgs];
  let level = named;
  for (const key of path) {
    let next = level.get(key) as Level | undefined;
    if (next === undefined) {
      next = new WeakMap();
      level.set(key, next);
    }
    level = next;
  }
  const byRow = level;
  const known = byRow.get(row) as Names | undefined;
  if (known !== undefined) return known;
  const names = readNames(state, row);
  byRow.set(row, names);
  return names;
}

function readNames(state: StoreState, row: NotificationRow): Names {
  if (row.org_id === null) {
    const change = agentChange(row);
    // a confirmed pairing from another computer names the new agent (the target); every other action the acting one
    const subject = change.action === 'agent_paired_remote' ? change.target : change.agent;
    const agent = row.kind === ACCOUNT_KIND ? agentName(state, subject) : null;
    return { org: null, wg: null, task: null, subject: null, agent };
  }
  const directory = selectDirectory(row.org_id)(state);
  const title = row.task_id === null || row.wg_id === null ? null : selectTitle(row.wg_id, row.task_id, null)(state);
  // the person of the row: who accepted (a member or a device), who admitted, which support person
  const invited = detailText(row, 'subject');
  const admin = detailText(row, 'admin');
  const person = detailText(row, 'person');
  const sender = detailText(row, 'from');
  const subject =
    row.kind === 'invite.accepted' && invited !== ''
      ? (directory.members.get(invited) ?? deviceLabel(state, row.org_id, invited))
      : row.kind === 'org.admitted' && admin !== ''
        ? (directory.members.get(admin) ?? null)
        : row.kind === 'support.access' && person !== ''
          ? (state.support.orgs[row.org_id]?.people[person] ?? null)
          : row.kind === DIRECT_KIND && sender !== ''
            ? (directory.members.get(sender) ?? null)
            : null;
  return {
    org: directory.orgName,
    wg: row.wg_id === null ? null : (directory.workgroups.get(row.wg_id) ?? null),
    // work management on: the task's key (or handle) before its title (ADR-906 section 2; WM-06)
    task: title?.status === 'verified' ? keyedTitle(state, row.task_id!, title.text) : null,
    subject,
    agent: null,
    ...(MILESTONE_KINDS.includes(row.kind) && { milestone: milestoneTitle(state, row) }),
    // the person of a kind of the registry: a member's name from the verified profiles, never an ID
    ...(isWorkKind(row.kind) &&
      detailText(row, 'by') !== '' && { by: directory.members.get(detailText(row, 'by')) ?? null }),
    ...(row.kind === 'sprint.state' && { sprint: sprintName(state, row) }),
    ...(isWorkKind(row.kind) && !WORK_KINDS[row.kind]!.offToo && !workManagementOn(state) && { off: true }),
  };
}

/** The sealed name of the sprint of a `sprint.state` row: the newest verified `sprint.profile` of the sprint (the
 *  detail's `sprint_id`) in the organization's scope; null while it is not read or cannot be opened (invariant 16). */
function sprintName(state: StoreState, row: NotificationRow): string | null {
  const sprint = detailText(row, 'sprint_id');
  const scope = state.events[row.org_id!];
  if (sprint === '' || scope === undefined) return null;
  const body = newestByRef(scope, SPRINT_PROFILE).get(sprint)?.body;
  return isRecord(body) && typeof body.name === 'string' ? body.name : null;
}

/**
 * The title of the milestone of a `milestone.*` row: the newest verified `milestone.profile` of the milestone (the
 * detail's `milestone`) in its scope - its workgroup's (the row's `wg_id`) or the organization's - null while it is not
 * read or cannot be opened.
 */
function milestoneTitle(state: StoreState, row: NotificationRow): string | null {
  const milestone = detailText(row, 'milestone');
  const scope = state.events[row.wg_id ?? row.org_id!];
  if (milestone === '' || scope === undefined) return null;
  const body = newestByRef(scope, MILESTONE_PROFILE).get(milestone)?.body;
  return isRecord(body) && typeof body.title === 'string' ? body.title : null;
}
