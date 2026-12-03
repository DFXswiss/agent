// Notification texts (06-web.md section 6.2): built client-side from the kind and decrypted names (fallbacks when not
// read yet), the click targets, and the names read from verified events (org, workgroup, task title, member or device
// as the subject of an accepted invitation).
import { describe, expect, it } from 'vitest';
import type { EventEntry } from '../../../src/core/store/slices/events';
import { putEvents } from '../../../src/core/store/slices/events';
import { createStore } from '../../../src/core/store';
import { setAgents } from '../../../src/core/store/slices/agents';
import {
  agentChange,
  AGENT_ACTIONS,
  attentionOf,
  COMPLETED_REF,
  type Names,
  notificationMessage,
  notificationNames,
  notificationOrg,
  notificationTarget,
  OPERATOR_REASONS,
  REPLY_KIND,
  SKILLS_KIND,
  skillsError,
  switchedOf,
} from '../../../src/core/notifications/text';
import { notification } from './rows';

const ORG = '0190f000-0000-7000-8000-00000000000a';
const WG = '0190f000-0000-7000-8000-00000000000b';
const TASK = '0190f000-0000-7000-8000-00000000000c';
const USER = '0190f000-0000-7000-8000-00000000000d';
const DEVICE = '0190f000-0000-7000-8000-00000000000e';

const NAMES = { org: 'Acme', wg: 'Research', task: 'Fix the build', subject: 'Bob', agent: 'Claude Code' };
const FALLBACK = { org: 'an organization', wg: 'a workgroup', task: 'a task', subject: 'Someone', agent: 'an agent' };
const NONE = { org: null, wg: null, task: null, subject: null, agent: null };

describe('notificationMessage', () => {
  it('names the level of a whiteboard entry', () => {
    expect(notificationMessage(notification('n1'), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.whiteboard.org',
      params: { org: 'Acme' },
    });
    expect(notificationMessage(notification('n1', { wg_id: WG }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.whiteboard.workgroup',
      params: { wg: 'Research', org: 'Acme' },
    });
    expect(notificationMessage(notification('n1', { wg_id: WG, task_id: TASK }), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.whiteboard.task',
      params: { task: 'Fix the build', org: 'Acme' },
    });
  });

  it('builds the other kinds and falls back for missing names', () => {
    const message = (kind: string, names: Names = NAMES) =>
      notificationMessage(notification('n1', { kind, task_id: TASK, wg_id: WG }), names, FALLBACK);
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
    const row = notification('n1', { kind: 'org.admitted', org_id: ORG, ref: USER });
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.org.admitted',
      params: { subject: 'Bob', org: 'Acme' },
    });
    expect(notificationMessage(row, NONE, FALLBACK)).toEqual({
      key: 'notifications.text.org.admitted',
      params: { subject: 'Someone', org: 'an organization' },
    });
    expect(notificationTarget(row)).toBe(`/o/${ORG}`);
  });

  it('names the category and the reason of a task that needs attention (KOR-39)', () => {
    const message = (ref: string | null) =>
      notificationMessage(
        notification('n1', { kind: 'task.attention', task_id: TASK, wg_id: WG, ref }),
        NAMES,
        FALLBACK,
      );
    expect(message('needs_decision:question:3')).toEqual({
      key: 'notifications.text.task.attention.needs_decision',
      params: { task: 'Fix the build', org: 'Acme' },
      reason: 'attention.reason.question',
    });
    expect(message('blocked:device_unreachable:wg')).toEqual({
      key: 'notifications.text.task.attention.blocked',
      params: { task: 'Fix the build', org: 'Acme' },
      reason: 'attention.reason.device_unreachable',
    });
    expect(message('blocked:later_reason:4').reason).toBe('attention.generic.blocked');
    for (const ref of [null, 'working:working:1', 'needs_decision::1', '']) {
      expect(message(ref)).toEqual({
        key: 'notifications.text.task.attention',
        params: { task: 'Fix the build', org: 'Acme' },
      });
    }
    expect(attentionOf({ ref: 'needs_decision:approval:2' })).toEqual({
      category: 'needs_decision',
      reason: 'approval',
    });
  });
});

describe('notificationTarget', () => {
  it('leads to the board, the task or the members', () => {
    expect(notificationTarget(notification('n1', { org_id: ORG }))).toBe(`/o/${ORG}/whiteboard`);
    expect(notificationTarget(notification('n1', { org_id: ORG, wg_id: WG }))).toBe(`/o/${ORG}/w/${WG}/whiteboard`);
    expect(notificationTarget(notification('n1', { org_id: ORG, wg_id: WG, task_id: TASK }))).toBe(
      `/o/${ORG}/t/${TASK}?tab=whiteboard`,
    );
    expect(notificationTarget(notification('n1', { org_id: ORG, kind: 'task.idle', task_id: TASK }))).toBe(
      `/o/${ORG}/t/${TASK}`,
    );
    expect(notificationTarget(notification('n1', { org_id: ORG, kind: 'task.failed' }))).toBe(`/o/${ORG}`);
    expect(
      notificationTarget(notification('n1', { org_id: ORG, kind: 'prompt.waiting_for_device', task_id: TASK })),
    ).toBe(`/o/${ORG}/t/${TASK}`);
    expect(notificationTarget(notification('n1', { org_id: ORG, kind: 'invite.accepted' }))).toBe(`/o/${ORG}/members`);
    expect(notificationTarget(notification('n1', { org_id: ORG, kind: 'rotation.required' }))).toBe(
      `/o/${ORG}/members`,
    );
    expect(notificationTarget(notification('n1', { org_id: ORG, kind: 'later.kind' }))).toBe(`/o/${ORG}`);
    // the situation view (the org's home) holds the entry of a task that needs attention
    expect(notificationTarget(notification('n1', { org_id: ORG, kind: 'task.attention', task_id: TASK }))).toBe(
      `/o/${ORG}`,
    );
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
    const accepted = notification('n1', { kind: 'invite.accepted', org_id: ORG, ref: USER });
    expect(notificationNames(state, accepted)).toEqual({
      org: 'Acme',
      wg: null,
      task: null,
      subject: 'Bob',
      agent: null,
    });
    const task = notification('n2', { kind: 'task.idle', org_id: ORG, wg_id: WG, task_id: TASK });
    expect(notificationNames(state, task)).toEqual({
      org: 'Acme',
      wg: 'Research',
      task: 'Fix the build',
      subject: null,
      agent: null,
    });
    const unknown = notification('n3', { kind: 'task.idle', org_id: ORG, wg_id: 'other', task_id: TASK });
    expect(notificationNames(state, unknown)).toMatchObject({ wg: null, task: null });
  });

  it('names a device by its newest verified label and nothing without events', () => {
    const store = createStore();
    const accepted = notification('n1', { kind: 'invite.accepted', org_id: ORG, ref: DEVICE });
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
    expect(notificationNames(store.getState(), { ...accepted, ref: null }).subject).toBeNull();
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
    const admitted = (ref: string | null) => notification('n1', { kind: 'org.admitted', org_id: ORG, ref });
    expect(notificationNames(state, admitted(USER)).subject).toBe('Ada');
    expect(notificationNames(state, admitted(DEVICE)).subject).toBeNull();
    expect(notificationNames(state, admitted(null)).subject).toBeNull();
    const other = notification('n2', { kind: 'task.idle', org_id: ORG, ref: USER });
    expect(notificationNames(state, other).subject).toBeNull();
  });
});

describe('notificationNames caching', () => {
  it('returns the same object while events and row are unchanged', () => {
    const store = createStore();
    const row = notification('n1', { org_id: ORG });
    const first = notificationNames(store.getState(), row);
    expect(notificationNames(store.getState(), row)).toBe(first);
    putEvents(store, ORG, [verified(ORG, { kind: 'org.profile' }, { name: 'Acme' })]);
    expect(notificationNames(store.getState(), row)).not.toBe(first);
    expect(notificationNames(store.getState(), row).org).toBe('Acme');
  });
});

describe('requests to the operator and computers needed (ADR-079)', () => {
  const request = (ref: string | null) => notification('n1', { kind: 'operator.request', org_id: null, ref });

  it('names the reason and the organization by its ID; an unknown or missing reason generically', () => {
    for (const reason of OPERATOR_REASONS) {
      expect(notificationMessage(request(`${reason}:${ORG}`), NAMES, FALLBACK)).toEqual({
        key: `notifications.text.operator.${reason}`,
        params: { org: ORG },
      });
    }
    expect(notificationMessage(request(`later_reason:${ORG}`), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.operator.unknown',
      params: { org: ORG },
    });
    expect(notificationMessage(request(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.operator.unknown',
      params: { org: '' },
    });
    expect(notificationTarget(request(`credit_exhausted:${ORG}`))).toBe('/settings');
  });

  it('asks the admins for a computer of the workgroup and leads to the devices', () => {
    const row = notification('n1', { kind: 'device.needed', org_id: ORG, wg_id: WG });
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.device.needed',
      params: { wg: 'Research', org: 'Acme' },
    });
    expect(notificationMessage(row, NONE, FALLBACK)).toEqual({
      key: 'notifications.text.device.needed',
      params: { wg: 'a workgroup', org: 'an organization' },
    });
    expect(notificationTarget(row)).toBe(`/o/${ORG}/devices`);
  });
});

describe('a skill source that could not be used (ADR-433 section 5)', () => {
  const failed = (ref: string | null) =>
    notification('n1', { kind: SKILLS_KIND, org_id: ORG, wg_id: WG, task_id: TASK, ref });

  it('names the task, the organization and the skill error, and leads to the settings', () => {
    const row = failed('skills:0190f000-0000-7000-8000-0000000000f1:symlink');
    expect(skillsError(row)).toBe('symlink');
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.skills.failed',
      params: { task: 'Fix the build', org: 'Acme', error: 'symlink' },
    });
    expect(notificationTarget(row)).toBe('/settings');
  });

  it('makes its own organization the active one, so the settings show the failed source (review 1 round 13)', () => {
    const row = failed('skills::source_not_found');
    expect(notificationOrg(row)).toBe(ORG);
    expect(notificationOrg(row, false)).toBeNull(); // no member: nothing to switch to
    expect(notificationOrg(notification('n1', { kind: 'task.failed', org_id: ORG }))).toBeNull(); // its path names it
  });

  it('reads no error from a reference without the skills prefix, or none', () => {
    expect(skillsError(failed('skills::settings_unreadable'))).toBe('settings_unreadable');
    expect(skillsError(failed('other:x:symlink'))).toBe('');
    expect(skillsError(failed('skills'))).toBe('');
    expect(skillsError(failed(null))).toBe('');
    expect(notificationMessage(failed(null), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.skills.failed',
      params: { task: 'a task', org: 'an organization', error: '' },
    });
  });
});

describe('account-level notifications of an agent (11-agent-access.md section 8)', () => {
  const AGENT = '0190f000-0000-7000-8000-0000000000a1';
  const change = (ref: string | null) => notification('n1', { kind: 'agent.account_change', org_id: null, ref });

  it('splits the reference into action, acting agent and target', () => {
    expect(agentChange(change(`passkey_removed:${AGENT}:cred`))).toEqual({
      action: 'passkey_removed',
      agent: AGENT,
      target: 'cred',
    });
    expect(agentChange(change(`agent_revoked:${AGENT}:a:b`)).target).toBe('a:b');
    expect(agentChange(change(null))).toEqual({ action: '', agent: '', target: '' });
  });

  it('names every action with the agent, unknown actions generically', () => {
    for (const action of AGENT_ACTIONS) {
      expect(notificationMessage(change(`${action}:${AGENT}:`), NAMES, FALLBACK)).toEqual({
        key: `notifications.text.agent.${action}`,
        params: { agent: 'Claude Code' },
      });
    }
    expect(notificationMessage(change(`odd:${AGENT}:`), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.agent.unknown',
      params: { agent: 'an agent' },
    });
  });

  it('leads to the settings; an org-less row of another kind too', () => {
    expect(notificationTarget(change(`agent_revoked:${AGENT}:`))).toBe('/settings');
    expect(notificationTarget(notification('n2', { org_id: null }))).toBe('/settings');
  });

  it('reads the agent name from the opened labels, and refreshes when the list changes', () => {
    const store = createStore();
    const row = change(`agent_revoked:${AGENT}:`);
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
    expect(notificationNames(store.getState(), change(`agent_paired_remote::${AGENT}`)).agent).toBe('Claude Code');
    expect(notificationNames(store.getState(), notification('n3', { org_id: null })).agent).toBeNull();
  });
});

describe('model switches (ADR-081 section 5)', () => {
  const switched = (ref: string | null) =>
    notification('n1', { kind: 'model.switched', org_id: ORG, wg_id: WG, task_id: TASK, ref });

  it('reads from, to and the release from the ref and refuses anything else', () => {
    const until = '2026-11-21T14:05:00.000Z';
    expect(switchedOf({ ref: `subscription:platform:${until}` })).toEqual({
      from: 'subscription',
      to: 'platform',
      until: Date.parse(until),
    });
    expect(switchedOf({ ref: 'platform:subscription:' })).toEqual({
      from: 'platform',
      to: 'subscription',
      until: null,
    });
    expect(switchedOf({ ref: 'operator:platform:' })).toEqual({ from: 'operator', to: 'platform', until: null });
    for (const ref of [
      null,
      'auto:platform:',
      'subscription:other:',
      'subscription:platform',
      'subscription:platform:2026-11-21',
      'subscription:platform:2026-13-41T14:05:00.000Z',
    ]) {
      expect(switchedOf({ ref })).toBeNull();
    }
  });

  it('names the task, the accesses and the release, generically for a malformed ref, and leads to the task', () => {
    const until = '2026-11-21T14:05:00.000Z';
    expect(notificationMessage(switched(`subscription:platform:${until}`), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.model.switched.until',
      params: { task: 'Fix the build', org: 'Acme' },
      switched: { from: 'subscription', to: 'platform', until: Date.parse(until) },
    });
    expect(notificationMessage(switched('platform:subscription:'), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.model.switched.to',
      params: { task: 'a task', org: 'an organization' },
      switched: { from: 'platform', to: 'subscription', until: null },
    });
    expect(notificationMessage(switched('auto:x:'), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.model.switched',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(notificationTarget(switched(null))).toBe(`/o/${ORG}/t/${TASK}`);
  });
});

describe('agreements with people (ADR-351)', () => {
  const ENTRY = '0190f000-0000-7000-8000-00000000000f';
  const row = (kind: string, ref: string | null, task: string | null = TASK) =>
    notification('n1', { kind, ref, org_id: ORG, wg_id: WG, task_id: task });

  it('tells the person a task was assigned to them and leads to the task', () => {
    const assigned = row('task.attention', 'needs_decision:assigned:2');
    expect(notificationMessage(assigned, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.task.assigned',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(notificationTarget(assigned)).toBe(`/o/${ORG}/t/${TASK}`);
    // without a task it stays at the situation view
    expect(notificationTarget(row('task.attention', 'needs_decision:assigned:2', null))).toBe(`/o/${ORG}`);
  });

  it('names a new message and the completion, and leads to the board or the task', () => {
    expect(notificationMessage(row('task.reply', ENTRY), NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.task.reply',
      params: { task: 'Fix the build', org: 'Acme' },
    });
    expect(notificationMessage(row('task.reply', COMPLETED_REF), NONE, FALLBACK)).toEqual({
      key: 'notifications.text.task.reply.completed',
      params: { task: 'a task', org: 'an organization' },
    });
    expect(notificationTarget(row(REPLY_KIND, ENTRY))).toBe(`/o/${ORG}/t/${TASK}?tab=whiteboard`);
    expect(notificationTarget(row(REPLY_KIND, COMPLETED_REF))).toBe(`/o/${ORG}/t/${TASK}`);
    expect(notificationTarget(notification('n1', { kind: REPLY_KIND, org_id: ORG, ref: ENTRY }))).toBe(`/o/${ORG}`);
    expect(notificationTarget(notification('n1', { kind: REPLY_KIND, org_id: ORG, task_id: TASK, ref: ENTRY }))).toBe(
      `/o/${ORG}/t/${TASK}`,
    );
  });
});

describe('DFX support (ADR-096)', () => {
  const row = (kind: string, ref: string | null, wg: string | null = WG) =>
    notification('n1', { kind, ref, wg_id: wg });

  it('names releases, a first access and changes of the support persons', () => {
    const message = (kind: string, ref: string | null, names: Names = NAMES) =>
      notificationMessage(row(kind, ref), names, FALLBACK);
    for (const [ref, change] of [
      ['grant:read', 'read'],
      ['grant:write', 'write'],
      ['revoke', 'revoke'],
      ['grant:admin', 'unknown'],
    ]) {
      expect(message('support.release', ref!)).toEqual({
        key: `notifications.text.support.release.${change}`,
        params: { wg: 'Research', org: 'Acme' },
      });
    }
    expect(message('support.release', null).key).toBe('notifications.text.support.release.unknown');
    expect(message('support.access', USER, NONE)).toEqual({
      key: 'notifications.text.support.access',
      params: { subject: 'Someone', wg: 'a workgroup', org: 'an organization' },
    });
    expect(message('support.people', `joined:${USER}`).key).toBe('notifications.text.support.people.joined');
    expect(message('support.people', `left:${USER}`).key).toBe('notifications.text.support.people.left');
    expect(message('support.people', 'moved').key).toBe('notifications.text.support.people.unknown');
    expect(message('support.people', null).key).toBe('notifications.text.support.people.unknown');
  });

  it('leads members to the workgroup settings and a support person to the support area', () => {
    expect(notificationTarget(row('support.release', 'revoke'))).toBe(`/o/${ORG}/w/${WG}/settings`);
    expect(notificationTarget(row('support.access', USER))).toBe(`/o/${ORG}/w/${WG}/settings`);
    expect(notificationTarget(row('support.access', USER, null))).toBe(`/o/${ORG}/workgroups`);
    expect(notificationTarget(row('support.people', `left:${USER}`, null))).toBe(`/o/${ORG}/workgroups`);
    expect(notificationTarget(row('support.release', 'grant:read'), false)).toBe('/support');
    expect(notificationTarget(row('task.idle', null), false)).toBe(`/o/${ORG}`);
  });

  it('names the support person of a first access from the support list of the organization', () => {
    const store = createStore();
    const names = () => notificationNames(store.getState(), row('support.access', USER));
    expect(names().subject).toBeNull();
    store.update('support', (support) => ({
      ...support,
      orgs: { [ORG]: { status: 'ready', code: null, releases: [], people: { [USER]: 'Sam' } } },
    }));
    expect(names().subject).toBe('Sam');
    expect(notificationNames(store.getState(), row('support.people', `left:${USER}`)).subject).toBeNull();
  });
});
