// Notification texts (06-web.md section 6.2): built client-side from the kind, the hub's detail and decrypted names
// (fallbacks when not read yet), the routes of the hub's targets, and the names read from verified events (org,
// workgroup, task title, member or device as the subject of an accepted invitation). The client reads no `ref`.
import { describe, expect, it } from 'vitest';
import type { EventEntry } from '../../../src/core/store/slices/events';
import { putEvents } from '../../../src/core/store/slices/events';
import { createStore } from '../../../src/core/store';
import { setAgents } from '../../../src/core/store/slices/agents';
import {
  ACCESS_NONE_KIND,
  accessNoneUntil,
  agentChange,
  AGENT_ACTIONS,
  attentionOf,
  DIRECT_KIND,
  type Names,
  notificationMessage,
  notificationNames,
  notificationOrg,
  notificationTarget,
  MONITOR_EVENTS,
  MONITOR_KIND,
  OPERATOR_REASONS,
  REPLY_KIND,
  SKILLS_KIND,
  switchedOf,
  targetFeature,
} from '../../../src/core/notifications/text';
import {
  isNotificationRow,
  type NotificationRow,
  type NotificationTarget,
} from '../../../src/core/store/slices/notifications';
import { notification } from './rows';

const ORG = '0190f000-0000-7000-8000-00000000000a';
const WG = '0190f000-0000-7000-8000-00000000000b';
const TASK = '0190f000-0000-7000-8000-00000000000c';
const USER = '0190f000-0000-7000-8000-00000000000d';
const DEVICE = '0190f000-0000-7000-8000-00000000000e';
const SUB = '0190f000-0000-7000-8000-0000000000f1';

const NAMES = { org: 'Acme', wg: 'Research', task: 'Fix the build', subject: 'Bob', agent: 'Claude Code' };
const FALLBACK = { org: 'an organization', wg: 'a workgroup', task: 'a task', subject: 'Someone', agent: 'an agent' };
const NONE = { org: null, wg: null, task: null, subject: null, agent: null };

type Detail = NotificationRow['detail'];

describe('notificationMessage', () => {
  it('names the level of a whiteboard entry from the hub target', () => {
    const board = (overrides: Partial<NotificationRow>) =>
      notificationMessage(notification('n1', overrides), NAMES, FALLBACK);
    expect(board({})).toEqual({ key: 'notifications.text.whiteboard.org', params: { org: 'Acme' } });
    expect(board({ wg_id: WG, target: { kind: 'board', level: 'workgroup', org: ORG, wg: WG } })).toEqual({
      key: 'notifications.text.whiteboard.workgroup',
      params: { wg: 'Research', org: 'Acme' },
    });
    expect(
      board({ wg_id: WG, task_id: TASK, target: { kind: 'board', level: 'task', org: ORG, wg: WG, task: TASK } }),
    ).toEqual({ key: 'notifications.text.whiteboard.task', params: { task: 'Fix the build', org: 'Acme' } });
    // the row's IDs decide nothing: a task without a workgroup is the org's board when the hub says so
    expect(board({ task_id: TASK })).toEqual({ key: 'notifications.text.whiteboard.org', params: { org: 'Acme' } });
    expect(board({ wg_id: WG, task_id: TASK })).toEqual({
      key: 'notifications.text.whiteboard.org',
      params: { org: 'Acme' },
    });
    // a target that is no board names no level
    expect(board({ wg_id: WG, target: { kind: 'org', org: ORG } })).toEqual({
      key: 'notifications.text.whiteboard.org',
      params: { org: 'Acme' },
    });
  });

  it('builds the other kinds and falls back for missing names', () => {
    const message = (kind: string, names: Names = NAMES) =>
      notificationMessage(notification('n1', { kind, task_id: TASK, wg_id: WG, detail: {} }), names, FALLBACK);
    expect(message('task.idle')).toEqual({
      key: 'notifications.text.task.idle',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(message('task.failed', NONE)).toEqual({
      key: 'notifications.text.task.failed',
      params: { task: 'a task', org: 'an organization' },
    });
    expect(message('prompt.waiting_for_device')).toEqual({
      key: 'notifications.text.prompt.waiting_for_device',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(message('invite.accepted', NONE)).toEqual({
      key: 'notifications.text.invite.accepted',
      params: { subject: 'Someone', org: 'an organization' },
    });
    expect(message('rotation.required')).toEqual({
      key: 'notifications.text.rotation.required',
      params: { org: 'Acme' },
    });
    expect(message('later.kind')).toEqual({ key: 'notifications.text.unknown', params: { org: 'Acme' } });
  });

  it('names the admitting admin of org.admitted, or falls back (ADR-060)', () => {
    const row = notification('n1', { kind: 'org.admitted', detail: { admin: USER } });
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.org.admitted',
      params: { subject: 'Bob', org: 'Acme' },
    });
    expect(notificationMessage(row, NONE, FALLBACK)).toEqual({
      key: 'notifications.text.org.admitted',
      params: { subject: 'Someone', org: 'an organization' },
    });
  });

  it('names the category and the reason of a task that needs attention (KOR-39)', () => {
    const message = (detail: Detail) =>
      notificationMessage(
        notification('n1', { kind: 'task.attention', task_id: TASK, wg_id: WG, detail }),
        NAMES,
        FALLBACK,
      );
    expect(message({ category: 'needs_decision', reason: 'question', occasion: 3 })).toEqual({
      key: 'notifications.text.task.attention.needs_decision',
      params: { task: 'Fix the build', org: 'Acme' },
      reason: 'attention.reason.question',
    });
    expect(message({ category: 'blocked', reason: 'device_unreachable', occasion: 'wg' })).toEqual({
      key: 'notifications.text.task.attention.blocked',
      params: { task: 'Fix the build', org: 'Acme' },
      reason: 'attention.reason.device_unreachable',
    });
    expect(message({ category: 'blocked', reason: 'later_reason', occasion: 4 }).reason).toBe(
      'attention.generic.blocked',
    );
    for (const detail of [null, { category: 'working', reason: 'working' }, { category: 'needs_decision' }]) {
      expect(message(detail)).toEqual({
        key: 'notifications.text.task.attention',
        params: { task: 'Fix the build', org: 'Acme' },
      });
    }
    expect(attentionOf({ detail: { category: 'needs_decision', reason: 'approval', occasion: 2 } })).toEqual({
      category: 'needs_decision',
      reason: 'approval',
    });
  });
});

describe('notificationTarget', () => {
  const to = (target: NotificationTarget, kind = 'task.idle') =>
    notificationTarget(notification('n1', { kind, target }));

  it('maps every target of the hub to its route', () => {
    expect(to({ kind: 'board', level: 'org', org: ORG })).toBe(`/o/${ORG}/whiteboard`);
    expect(to({ kind: 'board', level: 'workgroup', org: ORG, wg: WG })).toBe(`/o/${ORG}/w/${WG}/whiteboard`);
    expect(to({ kind: 'board', level: 'task', org: ORG, wg: WG, task: TASK })).toBe(
      `/o/${ORG}/t/${TASK}?tab=whiteboard`,
    );
    expect(to({ kind: 'task', org: ORG, task: TASK })).toBe(`/o/${ORG}/t/${TASK}`);
    expect(to({ kind: 'org', org: ORG })).toBe(`/o/${ORG}`);
    expect(to({ kind: 'members', org: ORG })).toBe(`/o/${ORG}/members`);
    expect(to({ kind: 'devices', org: ORG })).toBe(`/o/${ORG}/devices`);
    expect(to({ kind: 'workgroups', org: ORG })).toBe(`/o/${ORG}/workgroups`);
    expect(to({ kind: 'workgroup_settings', org: ORG, wg: WG })).toBe(`/o/${ORG}/w/${WG}/settings`);
    expect(to({ kind: 'settings' })).toBe('/settings');
    expect(to({ kind: 'subscriptions', subscription: SUB })).toBe(`/subscriptions/all?login=${SUB}`);
    expect(to({ kind: 'subscriptions' })).toBe('/subscriptions');
  });

  it('leads a support person who is no member of the organization to the support area (the client check)', () => {
    const support = notification('n1', {
      kind: 'support.release',
      target: { kind: 'workgroup_settings', org: ORG, wg: WG },
    });
    expect(notificationTarget(support, false)).toBe('/support');
    expect(notificationTarget(support, true)).toBe(`/o/${ORG}/w/${WG}/settings`);
    // other kinds keep their target, and an account-level row has no organization to be a member of
    expect(
      notificationTarget(notification('n1', { kind: 'task.idle', target: { kind: 'org', org: ORG } }), false),
    ).toBe(`/o/${ORG}`);
    const account = notification('n1', { kind: 'support.release', org_id: null, target: { kind: 'settings' } });
    expect(notificationTarget(account, false)).toBe('/settings');
  });
});

let seq = 0;
function verified(scopeId: string, header: Record<string, unknown>, body: unknown, status = 'verified'): EventEntry {
  seq += 1;
  return {
    org: ORG,
    scopeId,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status: status as EventEntry['status'],
    code: null,
    header: status === 'verified' ? header : null,
    body,
  };
}

describe('notificationNames', () => {
  it('reads org, workgroup, task title and the accepted member from verified events', () => {
    const store = createStore();
    putEvents(store, ORG, [
      verified(ORG, { kind: 'org.profile', author: USER }, { name: 'Acme' }),
      verified(ORG, { kind: 'wg.profile', wg: WG, author: USER }, { name: 'Research' }),
      verified(ORG, { kind: 'member.profile', ref: USER, author: USER }, { display_name: 'Bob' }),
    ]);
    putEvents(store, WG, [verified(WG, { kind: 'task.meta', task: TASK, id: 't1' }, { title: 'Fix the build' })]);
    const state = store.getState();
    const accepted = notification('n1', { kind: 'invite.accepted', detail: { subject: USER } });
    expect(notificationNames(state, accepted)).toEqual({
      org: 'Acme',
      wg: null,
      task: null,
      subject: 'Bob',
      agent: null,
    });
    const task = notification('n2', { kind: 'task.idle', wg_id: WG, task_id: TASK, detail: {} });
    expect(notificationNames(state, task)).toEqual({
      org: 'Acme',
      wg: 'Research',
      task: 'Fix the build',
      subject: null,
      agent: null,
    });
    const unknown = notification('n3', { kind: 'task.idle', wg_id: 'other', task_id: TASK, detail: {} });
    expect(notificationNames(state, unknown)).toMatchObject({ wg: null, task: null });
  });

  it('names a device by its newest verified label and nothing without events', () => {
    const store = createStore();
    const accepted = notification('n1', { kind: 'invite.accepted', detail: { subject: DEVICE } });
    expect(notificationNames(store.getState(), accepted).subject).toBeNull();
    putEvents(store, ORG, [
      verified(ORG, { kind: 'device.profile', ref: DEVICE }, { label: 'Old' }),
      verified(ORG, { kind: 'device.profile', ref: DEVICE }, { label: 'Studio' }),
      verified(ORG, { kind: 'device.profile', ref: 'other' }, { label: 'Other' }),
      verified(ORG, { kind: 'device.profile', ref: DEVICE }, { nolabel: true }),
      verified(ORG, { kind: 'device.profile', ref: DEVICE }, { label: 'Forged' }, 'unverifiable'),
      verified(ORG, { kind: 'org.profile' }, { name: 'Acme' }),
    ]);
    expect(notificationNames(store.getState(), accepted).subject).toBe('Studio');
    expect(notificationNames(store.getState(), { ...accepted, detail: null }).subject).toBeNull();
  });
});

describe('notificationNames of org.admitted', () => {
  it('names the admitting admin from the org directory, never a device, and no subject for other kinds', () => {
    const store = createStore();
    putEvents(store, ORG, [
      verified(ORG, { kind: 'member.profile', ref: USER, author: USER }, { display_name: 'Ada' }),
      verified(ORG, { kind: 'device.profile', ref: DEVICE }, { label: 'Studio' }),
    ]);
    const state = store.getState();
    const admitted = (detail: Detail) => notification('n1', { kind: 'org.admitted', detail });
    expect(notificationNames(state, admitted({ admin: USER })).subject).toBe('Ada');
    expect(notificationNames(state, admitted({ admin: DEVICE })).subject).toBeNull();
    expect(notificationNames(state, admitted(null)).subject).toBeNull();
    const other = notification('n2', { kind: 'task.idle', detail: { admin: USER } });
    expect(notificationNames(state, other).subject).toBeNull();
  });
});

describe('notificationNames caching', () => {
  it('returns the same object while events and row are unchanged', () => {
    const store = createStore();
    const row = notification('n1');
    const first = notificationNames(store.getState(), row);
    expect(notificationNames(store.getState(), row)).toBe(first);
    putEvents(store, ORG, [verified(ORG, { kind: 'org.profile' }, { name: 'Acme' })]);
    expect(notificationNames(store.getState(), row)).not.toBe(first);
    expect(notificationNames(store.getState(), row).org).toBe('Acme');
  });
});

describe('requests to the operator and computers needed (ADR-079)', () => {
  const request = (detail: Detail) =>
    notification('n1', { kind: 'operator.request', org_id: null, detail, target: { kind: 'settings' } });

  it('names the reason and the organization by its ID; an unknown or missing reason generically', () => {
    for (const reason of OPERATOR_REASONS) {
      expect(notificationMessage(request({ reason, org: ORG }), NAMES, FALLBACK)).toEqual({
        key: `notifications.text.operator.${reason}`,
        params: { org: ORG },
      });
    }
    expect(notificationMessage(request({ reason: 'later_reason', org: ORG }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.operator.unknown',
      params: { org: ORG },
    });
    expect(notificationMessage(request(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.operator.unknown',
      params: { org: '' },
    });
  });

  it('asks the admins for a computer of the workgroup', () => {
    const row = notification('n1', { kind: 'device.needed', wg_id: WG, detail: { wg: WG } });
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.device.needed',
      params: { wg: 'Research', org: 'Acme' },
    });
    expect(notificationMessage(row, NONE, FALLBACK)).toEqual({
      key: 'notifications.text.device.needed',
      params: { wg: 'a workgroup', org: 'an organization' },
    });
  });
});

describe('a skill source that could not be used (ADR-433 section 5)', () => {
  const failed = (detail: Record<string, unknown> | null) =>
    notification('n1', {
      kind: SKILLS_KIND,
      org_id: ORG,
      wg_id: WG,
      task_id: TASK,
      ref: 'skills:0190f000-0000-7000-8000-0000000000f1:symlink',
      detail,
      target: { kind: 'org_skills', org: ORG },
    });

  it("names the task, the organization and the hub's skill error, and leads to its organization's skills page", () => {
    const row = failed({ setting: '0190f000-0000-7000-8000-0000000000f1', error: 'symlink' });
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.skills.failed',
      params: { task: 'Fix the build', org: 'Acme', error: 'symlink' },
    });
    expect(notificationTarget(row)).toBe(`/o/${ORG}/skills`);
    // the page's section shows the active organization: the click makes the hub's target organization active first
    expect(notificationOrg(row)).toBe(ORG);
    expect(notificationOrg(row, false)).toBeNull(); // no member: nothing to switch to
    expect(notificationOrg({ ...row, target: { kind: 'org_skills' } })).toBeNull(); // a target without its organization
    const failedTask = notification('n1', { kind: 'task.failed', detail: {}, target: { kind: 'org', org: ORG } });
    expect(notificationOrg(failedTask)).toBeNull(); // its route names its organization
  });

  it('says what it can without a detail the hub could split', () => {
    expect(notificationMessage(failed(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.skills.failed',
      params: { task: 'a task', org: 'an organization', error: '' },
    });
  });
});

describe('the alerts of a monitor (ADR-940 section 7)', () => {
  const alert = (detail: Detail) =>
    notification('n1', {
      kind: MONITOR_KIND,
      wg_id: WG,
      task_id: TASK,
      ref: 'degraded',
      detail,
      target: { kind: 'task', org: ORG, task: TASK },
    });

  it("names the task and the hub's event, and leads to the task", () => {
    for (const event of MONITOR_EVENTS) {
      expect(notificationMessage(alert({ event }), NAMES, FALLBACK)).toEqual({
        key: `notifications.text.monitor.${event}`,
        params: { task: 'Fix the build', org: 'Acme' },
      });
    }
    expect(notificationTarget(alert({ event: 'stale' }))).toBe(`/o/${ORG}/t/${TASK}`);
  });

  it('says it generically for an event it does not know or without a detail the hub could split', () => {
    expect(notificationMessage(alert({ event: 'exploded' }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.monitor.unknown',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(notificationMessage(alert(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.monitor.unknown',
      params: { task: 'a task', org: 'an organization' },
    });
  });
});

describe('account-level notifications of an agent (11-agent-access.md section 8)', () => {
  const AGENT = '0190f000-0000-7000-8000-0000000000a1';
  const change = (detail: Detail) =>
    notification('n1', { kind: 'agent.account_change', org_id: null, detail, target: { kind: 'settings' } });

  it('reads action, acting agent and target from the detail', () => {
    expect(agentChange(change({ action: 'passkey_removed', agent: AGENT, target: 'cred' }))).toEqual({
      action: 'passkey_removed',
      agent: AGENT,
      target: 'cred',
    });
    expect(agentChange(change({ action: 'agent_paired_remote', agent: null, target: AGENT })).agent).toBe('');
    expect(agentChange(change(null))).toEqual({ action: '', agent: '', target: '' });
  });

  it('names every action with the agent, unknown actions generically', () => {
    for (const action of AGENT_ACTIONS) {
      expect(notificationMessage(change({ action, agent: AGENT, target: '' }), NAMES, FALLBACK)).toEqual({
        key: `notifications.text.agent.${action}`,
        params: { agent: 'Claude Code' },
      });
    }
    expect(notificationMessage(change(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.agent.unknown',
      params: { agent: 'an agent' },
    });
  });

  it('reads the agent name from the opened labels, and refreshes when the list changes', () => {
    const store = createStore();
    const row = change({ action: 'agent_revoked', agent: AGENT, target: '' });
    expect(notificationNames(store.getState(), row)).toEqual(NONE);
    setAgents(store, [
      {
        agentId: AGENT,
        state: 'active',
        label: { name: 'Claude Code', host: 'Mac' },
        createdAt: 'x',
        confirmedAt: 'x',
        claimedAt: null,
        lastUsedAt: null,
        revokedAt: null,
        replaces: null,
        remote: true,
        ownIdentity: false,
        heldIdentity: false,
        gen: null,
        revokedReason: null,
        sessionId: null,
      },
    ]);
    expect(notificationNames(store.getState(), row).agent).toBe('Claude Code');
    // a confirmed pairing from another computer has no acting agent: it names the new agent, its target
    const paired = change({ action: 'agent_paired_remote', agent: null, target: AGENT });
    expect(notificationNames(store.getState(), paired).agent).toBe('Claude Code');
    expect(notificationNames(store.getState(), notification('n3', { org_id: null })).agent).toBeNull();
  });
});

describe('model switches (ADR-081 section 5)', () => {
  const switched = (detail: Detail) => notification('n1', { kind: 'model.switched', wg_id: WG, task_id: TASK, detail });

  it('reads from, to and the release from the detail and refuses anything else', () => {
    const until = '2026-11-21T14:05:00.000Z';
    expect(switchedOf({ detail: { from: 'subscription', to: 'platform', until } })).toEqual({
      from: 'subscription',
      to: 'platform',
      until: Date.parse(until),
    });
    expect(switchedOf({ detail: { from: 'operator', to: 'platform', until: null } })).toEqual({
      from: 'operator',
      to: 'platform',
      until: null,
    });
    for (const detail of [
      null,
      { from: 'auto', to: 'platform', until: null },
      { from: 'subscription', to: 'other', until: null },
      { from: 'subscription', to: 'platform', until: 'soon' },
    ]) {
      expect(switchedOf({ detail })).toBeNull();
    }
  });

  it('names the task, the accesses and the release, generically without a detail', () => {
    const until = '2026-11-21T14:05:00.000Z';
    expect(notificationMessage(switched({ from: 'subscription', to: 'platform', until }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.model.switched.until',
      params: { task: 'Fix the build', org: 'Acme' },
      switched: { from: 'subscription', to: 'platform', until: Date.parse(until) },
    });
    expect(
      notificationMessage(switched({ from: 'platform', to: 'subscription', until: null }), NONE, FALLBACK),
    ).toEqual({
      key: 'notifications.text.model.switched.to',
      params: { task: 'a task', org: 'an organization' },
      switched: { from: 'platform', to: 'subscription', until: null },
    });
    expect(notificationMessage(switched(null), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.model.switched',
      params: { task: 'Fix the build', org: 'Acme' },
    });
  });
});

describe('no usable subscription of the organization (2026-12-14)', () => {
  const none = (detail: Detail) => notification('n1', { kind: ACCESS_NONE_KIND, detail });

  it('reads the release from the detail and refuses anything else', () => {
    const until = '2026-12-14T21:40:00.000Z';
    expect(accessNoneUntil({ detail: { until } })).toBe(Date.parse(until));
    for (const detail of [null, {}, { until: null }, { until: 'soon' }]) expect(accessNoneUntil({ detail })).toBeNull();
  });

  it('names the organization and the release, without one only the organization', () => {
    const until = '2026-12-14T21:40:00.000Z';
    expect(notificationMessage(none({ until }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.model.access_none.until',
      params: { org: 'Acme' },
      until: Date.parse(until),
    });
    expect(notificationMessage(none(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.model.access_none',
      params: { org: 'an organization' },
    });
  });
});

describe('agreements with people (ADR-351)', () => {
  const ENTRY = '0190f000-0000-7000-8000-00000000000f';
  const row = (kind: string, detail: Detail) => notification('n1', { kind, detail, wg_id: WG, task_id: TASK });

  it('tells the person a task was assigned to them', () => {
    const assigned = row('task.attention', { category: 'needs_decision', reason: 'assigned', occasion: 2 });
    expect(notificationMessage(assigned, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.task.assigned',
      params: { task: 'Fix the build', org: 'Acme' },
    });
  });

  it('names a new message and the completion', () => {
    expect(notificationMessage(row(REPLY_KIND, { completed: false, entry: ENTRY }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.task.reply',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(notificationMessage(row(REPLY_KIND, { completed: true }), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.task.reply.completed',
      params: { task: 'a task', org: 'an organization' },
    });
    expect(notificationMessage(row(REPLY_KIND, null), NAMES, FALLBACK).key).toBe('notifications.text.task.reply');
  });
});

describe('DFX support (ADR-096)', () => {
  const row = (kind: string, detail: Detail, wg: string | null = WG) => notification('n1', { kind, detail, wg_id: wg });

  it('names releases, a first access and changes of the support persons', () => {
    const message = (kind: string, detail: Detail, names: Names = NAMES) =>
      notificationMessage(row(kind, detail), names, FALLBACK);
    for (const change of ['read', 'write', 'revoke']) {
      expect(message('support.release', { change })).toEqual({
        key: `notifications.text.support.release.${change}`,
        params: { wg: 'Research', org: 'Acme' },
      });
    }
    expect(message('support.release', { change: 'admin' }).key).toBe('notifications.text.support.release.unknown');
    expect(message('support.release', null).key).toBe('notifications.text.support.release.unknown');
    expect(message('support.access', { person: USER }, NONE)).toEqual({
      key: 'notifications.text.support.access',
      params: { subject: 'Someone', wg: 'a workgroup', org: 'an organization' },
    });
    expect(message('support.people', { change: 'joined', user: USER }).key).toBe(
      'notifications.text.support.people.joined',
    );
    expect(message('support.people', { change: 'left', user: USER }).key).toBe(
      'notifications.text.support.people.left',
    );
    expect(message('support.people', { change: 'moved' }).key).toBe('notifications.text.support.people.unknown');
    expect(message('support.people', null).key).toBe('notifications.text.support.people.unknown');
  });

  it('names the support person of a first access from the support list of the organization', () => {
    const store = createStore();
    const names = () => notificationNames(store.getState(), row('support.access', { person: USER }));
    expect(names().subject).toBeNull();
    store.update('support', (support) => ({
      ...support,
      orgs: { [ORG]: { status: 'ready', code: null, releases: [], people: { [USER]: 'Sam' } } },
    }));
    expect(names().subject).toBe('Sam');
    expect(
      notificationNames(store.getState(), row('support.people', { change: 'left', user: USER })).subject,
    ).toBeNull();
  });
});

describe('merge rules the hub does not hold (ADR-1316 D-7)', () => {
  it('names the workgroup and the cause', () => {
    const key = (detail: Detail) =>
      notificationMessage(
        notification('n1', { kind: 'workgroup.merge_constraints', detail, wg_id: WG }),
        NAMES,
        FALLBACK,
      );
    for (const cause of ['stale', 'disputed']) {
      expect(key({ cause, scope_seq: 7 })).toEqual({
        key: `notifications.text.workgroup.merge_constraints.${cause}`,
        params: { wg: 'Research', org: 'Acme' },
      });
    }
    for (const detail of [null, { cause: 'other', scope_seq: 7 }]) {
      expect(key(detail).key).toBe('notifications.text.workgroup.merge_constraints.unknown');
    }
  });
});

describe('subscriptions that need their owner (2026-12-01)', () => {
  it('says why the platform does not log it in itself, and several of an organization lead to their list', () => {
    const row = (detail: Detail) =>
      notification('n1', { kind: 'subscription.attention', org_id: null, detail, target: { kind: 'subscriptions' } });
    expect(
      notificationMessage(row({ blocker: 'human_check', subscription: SUB, cause: 'x' }), NAMES, FALLBACK),
    ).toEqual({
      key: 'notifications.text.subscription.check',
      params: {},
    });
    const failed = row({ blocker: 'login_failed', subscription: SUB, cause: 'x' });
    expect(notificationMessage(failed, NAMES, FALLBACK).key).toBe('notifications.text.subscription.failed');
    expect(notificationMessage(row(null), NAMES, FALLBACK).key).toBe('notifications.text.subscription.login');
    const several = { ...row({ several: ORG }), target: { kind: 'subscriptions', org: ORG } } as const;
    expect(notificationMessage(several, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.subscription.several',
      params: {},
    });
    expect(notificationTarget(several)).toBe('/subscriptions/orgs');
    // that page is a route of a feature: while it is off the row has no way there, one subscription's row has
    expect(targetFeature(several)).toBe('org_subscriptions');
    expect(targetFeature({ target: { kind: 'subscriptions', subscription: SUB } })).toBeNull();
  });

  it('says why a subscription without a known address is in no list, and leads to its login by its ID', () => {
    // ADR-1892 section 6e: the hub names the record, whose login runs from the link (`UnlistedLogin.tsx`)
    const row = notification('n1', {
      kind: 'subscription.attention',
      org_id: null,
      detail: { blocker: 'manual', subscription: SUB, cause: 'address_unknown' },
      target: { kind: 'subscriptions', subscription: SUB },
    });
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.subscription.address',
      params: {},
    });
    expect(notificationTarget(row)).toBe(`/subscriptions/all?login=${SUB}`);
  });
});

describe('direct messages (ADR-1050 C5)', () => {
  const target = { kind: 'messages', org: ORG, with: USER };
  const row = (detail: Detail) => notification('n1', { kind: DIRECT_KIND, detail, target });

  it('names the sender from the org directory, or falls back', () => {
    expect(notificationMessage(row({ from: USER, message: 'm1' }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.message.direct',
      params: { subject: 'Bob', org: 'Acme' },
    });
    expect(notificationMessage(row(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.message.direct',
      params: { subject: 'Someone', org: 'an organization' },
    });
    const store = createStore();
    putEvents(store, ORG, [
      verified(ORG, { kind: 'member.profile', ref: USER, author: USER }, { display_name: 'Bea' }),
    ]);
    expect(notificationNames(store.getState(), row({ from: USER, message: 'm1' })).subject).toBe('Bea');
    expect(notificationNames(store.getState(), row({ from: DEVICE, message: 'm1' })).subject).toBeNull();
    expect(notificationNames(store.getState(), row(null)).subject).toBeNull();
  });

  it('leads to the conversation with the sender, and a row needs the other person of its target', () => {
    expect(notificationTarget(row({ from: USER, message: 'm1' }))).toBe(`/o/${ORG}/messages/${USER}`);
    // the conversation is a route of the feature `direct_messages`; other targets belong to none
    expect(targetFeature(row(null))).toBe('direct_messages');
    expect(targetFeature({ target: { kind: 'org', org: ORG } })).toBeNull();
    const raw = { ...row(null) } as unknown as Record<string, unknown>;
    expect(isNotificationRow(raw)).toBe(true);
    expect(isNotificationRow({ ...raw, target: { kind: 'messages', org: ORG } })).toBe(false);
    expect(isNotificationRow({ ...raw, target: { kind: 'messages', org: ORG, with: '' } })).toBe(false);
    expect(isNotificationRow({ ...raw, target: { kind: 'org', org: ORG, with: 5 } })).toBe(false);
  });
});
