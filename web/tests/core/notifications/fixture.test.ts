// The shared fixture of the notification rows (rule E-58): the hub test produces `every-kind.json` (each kind with the
// hub's `detail` and `target`), the agent tool prints it (`tests/platform/tool/test_inbox.py`) and this client renders
// it – the sentence from the detail and the route from the target, without reading `ref`.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { notificationMessage, notificationTarget } from '../../../src/core/notifications/text';
import { isNotificationRow, type NotificationRow } from '../../../src/core/store/slices/notifications';

const FIXTURE = join(
  import.meta.dirname,
  '../../../../contracts/fixtures/api/notifications-list.response/valid/every-kind.json',
);
const rows = (JSON.parse(readFileSync(FIXTURE, 'utf8')) as { notifications: NotificationRow[] }).notifications;

const O = '01930001-0000-7000-8000-000000000001';
const W = '01930002-0000-7000-8000-000000000002';
const T = '01930003-0000-7000-8000-000000000003';
const S = '01930040-0000-7000-8000-000000000040';
const D = '01930050-0000-7000-8000-000000000050';
const NAMES = { org: 'Acme', wg: 'Research', task: 'Fix', subject: 'Bob', agent: 'Claude' };

// [kind, message key, route] of every row, newest first, as the client showed them before the hub served them
const EXPECTED: readonly (readonly [string, string, string])[] = [
  ['whiteboard.entry', 'notifications.text.whiteboard.task', `/o/${O}/t/${T}?tab=whiteboard`],
  ['whiteboard.entry', 'notifications.text.whiteboard.workgroup', `/o/${O}/w/${W}/whiteboard`],
  ['whiteboard.entry', 'notifications.text.whiteboard.org', `/o/${O}/whiteboard`],
  ['task.idle', 'notifications.text.task.idle', `/o/${O}/t/${T}`],
  ['task.failed', 'notifications.text.task.failed', `/o/${O}/t/${T}`],
  ['task.attention', 'notifications.text.task.attention.needs_decision', `/o/${O}`],
  ['task.attention', 'notifications.text.task.assigned', `/o/${O}/t/${T}`],
  ['task.attention', 'notifications.text.task.attention.blocked', `/o/${O}`],
  ['task.reply', 'notifications.text.task.reply', `/o/${O}/t/${T}?tab=whiteboard`],
  ['task.reply', 'notifications.text.task.reply.completed', `/o/${O}/t/${T}`],
  ['prompt.waiting_for_device', 'notifications.text.prompt.waiting_for_device', `/o/${O}/t/${T}`],
  ['invite.accepted', 'notifications.text.invite.accepted', `/o/${O}/members`],
  ['org.admitted', 'notifications.text.org.admitted', `/o/${O}`],
  ['device.needed', 'notifications.text.device.needed', `/o/${O}/devices`],
  ['model.switched', 'notifications.text.model.switched.until', `/o/${O}/t/${T}`],
  ['model.switched', 'notifications.text.model.switched.to', `/o/${O}/t/${T}`],
  ['model.switched', 'notifications.text.model.switched', `/o/${O}/t/${T}`],
  ['agent.account_change', 'notifications.text.agent.passkey_removed', '/settings'],
  ['agent.account_change', 'notifications.text.agent.agent_paired_remote', '/settings'],
  ['agent.account_change', 'notifications.text.agent.agent_act', '/settings'],
  ['operator.request', 'notifications.text.operator.credit_exhausted', '/settings'],
  ['support.release', 'notifications.text.support.release.read', `/o/${O}/w/${W}/settings`],
  ['support.release', 'notifications.text.support.release.revoke', `/o/${O}/w/${W}/settings`],
  ['support.access', 'notifications.text.support.access', `/o/${O}/w/${W}/settings`],
  ['support.people', 'notifications.text.support.people.joined', `/o/${O}/workgroups`],
  ['subscription.attention', 'notifications.text.subscription.check', `/subscriptions/all?login=${S}`],
  ['rotation.required', 'notifications.text.rotation.required', `/o/${O}/members`],
  // the settings section of the hub's target organization (ADR-433 section 6)
  ['skills.failed', 'notifications.text.skills.failed', `/o/${O}/skills`],
  // a stale monitor opens its task (ADR-940 section 7)
  ['monitor.alert', 'notifications.text.monitor.stale', `/o/${O}/t/${T}`],
  // a session waits for the owner's laptop bridge (ADR-904 stage S4b)
  ['host.waiting', 'notifications.text.host.waiting', `/o/${O}/t/${T}`],
  // no subscription of the organization is usable until the release, or for an unknown time, to its admins (2026-12-14)
  ['model.access_none', 'notifications.text.model.access_none.until', `/o/${O}`],
  ['model.access_none', 'notifications.text.model.access_none', `/o/${O}`],
  // an open deploy request waits for the recipient's approval: its approval page (ADR-849 section 7)
  ['deploy.attention', 'notifications.text.deploy.attention', `/deploy/${D}/${'ab'.repeat(32)}`],
  // a measuring run of the organization stands still: the page of its runs (ADR-2852)
  ['measuring.standstill', 'notifications.text.measuring.standstill', `/o/${O}/repos/measuring`],
  // the hub keeps no current merge rules of a workgroup: its settings page, which offers the repair (ADR-1316 D-7)
  ['workgroup.merge_constraints', 'notifications.text.workgroup.merge_constraints.stale', `/o/${O}/w/${W}/settings`],
  // a listed branch turned red, and it is green again: everything behind the red branches (ADR-4979)
  ['branch.red', 'notifications.text.branch.red.causes', `/o/${O}/repos/dfxswiss/agent/branches`],
  ['branch.green', 'notifications.text.branch.green.causes', `/o/${O}/repos/dfxswiss/agent/branches`],
  // the standstill of a measuring run is over: the page of its runs again (ADR-2852)
  ['measuring.standstill_over', 'notifications.text.measuring.standstill_over', `/o/${O}/repos/measuring`],
  // rows of develop are soon too old and nobody renews them: the page of the runs, which has the setting too (ADR-2852)
  ['branch.expiring', 'notifications.text.branch.expiring.reasons', `/o/${O}/repos/measuring`],
];

describe('the shared fixture of every kind', () => {
  it('is a list of valid rows of every kind', () => {
    expect(rows.every(isNotificationRow)).toBe(true);
    expect(rows.map((row) => row.kind)).toEqual(EXPECTED.map(([kind]) => kind));
  });

  it('renders the sentence from the detail and the route from the target, without the reference', () => {
    for (const [index, row] of rows.entries()) {
      const [, key, route] = EXPECTED[index]!;
      // neither the reference nor the row's workgroup and task decide the sentence or the route (the whiteboard
      // level is the hub's target)
      const blind = { ...row, ref: null, wg_id: null, task_id: null };
      expect([notificationMessage(blind, NAMES, NAMES).key, notificationTarget(blind)]).toEqual([key, route]);
    }
  });
});
