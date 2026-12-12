// The three notifications of milestones (ADR-1049 section 4): the row with its target `milestone`, the sentence of
// each kind with the milestone's sealed title (the neutral word while it is not read), the way to the milestone's page
// and the pull of its title.
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { pullNames } from '../../../src/core/notifications/actions';
import { notificationMessage, notificationNames, notificationTarget } from '../../../src/core/notifications/text';
import { setConfig } from '../../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { isNotificationRow, MILESTONE_KINDS, NOTIFICATION_KINDS } from '../../../src/core/store/slices/notifications';
import { createStore } from '../../../src/core/store';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import { boardWorld } from '../whiteboards/world';
import { notification } from './rows';

const ORG = '0190f000-0000-7000-8000-00000000000a';
const M1 = '0190f000-0000-7000-8000-0000000000e1';
const WG = '0190f000-0000-7000-8000-0000000000ab';
const FALLBACK = { org: 'an org', wg: 'a wg', task: 'a task', subject: 'someone', agent: 'an agent' };
const NONE = { org: null, wg: null, task: null, subject: null, agent: null };

const row = (kind: string, overrides: Record<string, unknown> = {}) =>
  notification('n1', {
    kind,
    ref: `${M1}:2`,
    detail: { milestone: M1, seq: 2 },
    target: { kind: 'milestone', org: ORG, milestone: M1 },
    ...overrides,
  });

/** A verified `milestone.profile` of `ref` in `scope` at `seq`. */
const profile = (scope: string, seq: number, ref: string, body: unknown): EventEntry => ({
  org: ORG,
  scopeId: scope,
  scopeSeq: seq,
  receivedAt: null,
  event: {},
  status: 'verified',
  code: null,
  header: { id: `p${seq}`, kind: 'milestone.profile', ref },
  body,
});

describe('a notification of a milestone', () => {
  it('is one of the kinds, with the target of the milestone', () => {
    expect(MILESTONE_KINDS).toEqual(['milestone.at_risk', 'milestone.overdue', 'milestone.reached']);
    for (const kind of MILESTONE_KINDS) expect(NOTIFICATION_KINDS).toContain(kind);
    expect(isNotificationRow(row('milestone.reached'))).toBe(true);
    expect(isNotificationRow(row('milestone.reached', { target: { kind: 'milestone', org: ORG } }))).toBe(false);
    expect(
      isNotificationRow(row('milestone.reached', { target: { kind: 'milestone', org: ORG, milestone: '' } })),
    ).toBe(false);
  });

  it('says what happened with the sealed title, and without it while it is not read', () => {
    for (const kind of MILESTONE_KINDS) {
      const state = kind.slice('milestone.'.length);
      expect(notificationMessage(row(kind), { ...NONE, milestone: 'Staff login' }, FALLBACK)).toEqual({
        key: `milestones.notification.${state}`,
        params: { title: 'Staff login', org: 'an org' },
      });
    }
    expect(notificationMessage(row('milestone.overdue'), { ...NONE, milestone: null }, FALLBACK)).toEqual({
      key: 'milestones.notification.overdue.unnamed',
      params: { org: 'an org' },
    });
    expect(notificationMessage(row('milestone.reached'), NONE, FALLBACK).key).toBe(
      'milestones.notification.reached.unnamed',
    );
  });

  it('leads to the page of the milestone', () => {
    expect(notificationTarget(row('milestone.at_risk'))).toBe(`/o/${ORG}/milestones/${M1}`);
  });

  it('reads the title from the newest verified profile in the scope of the milestone', () => {
    const store = createStore();
    const at = (wg: string | null, detail: Record<string, unknown> = { milestone: M1, seq: 2 }) =>
      notificationNames(store.getState(), row('milestone.reached', { wg_id: wg, detail }));
    // nothing read yet
    expect(at(null).milestone).toBeNull();
    putEvents(store, ORG, [
      profile(ORG, 1, M1, { title: 'First', goal: 'G' }),
      profile(ORG, 2, M1, { title: 'Staff login', goal: 'G' }),
    ]);
    putEvents(store, WG, [profile(WG, 1, M1, { goal: 'no title' })]);
    expect(at(null).milestone).toBe('Staff login');
    // a milestone of a workgroup is sealed in its workgroup: a body without a title names nothing
    expect(at(WG).milestone).toBeNull();
    // a row whose detail names no milestone, and another milestone
    expect(at(null, {}).milestone).toBeNull();
    expect(at(null, { milestone: '0190f000-0000-7000-8000-0000000000e9' }).milestone).toBeNull();
    // the other kinds carry no milestone
    expect(notificationNames(store.getState(), notification('n2', { org_id: ORG }))).not.toHaveProperty('milestone');
  });
});

describe('the pull of the title', () => {
  const config = (on: boolean) => ({ ...older, features: { milestones: on } }) as PlatformConfig;

  it('pulls the profile of the milestone in its scope while the hub serves the kind', async () => {
    const w = await boardWorld({ member: true });
    const empty = { events: [], next_after: null, head: 0 };
    for (const scope of [w.org, w.wg, w.research]) w.client.on(`GET /v1/scopes/${scope}/events`, () => empty);
    setConfig(w.store, config(true));
    const target = (org: string) => ({ kind: 'milestone', org, milestone: M1 });
    await pullNames(w.context, [
      row('milestone.reached', { org_id: w.org, target: target(w.org) }),
      row('milestone.at_risk', { org_id: w.org, wg_id: w.research, target: target(w.org) }),
      // a workgroup bob does not read, and a row that names no milestone
      row('milestone.overdue', { org_id: w.org, wg_id: '0190f000-0000-7000-8000-0000000000ff', target: target(w.org) }),
      row('milestone.overdue', { org_id: w.org, detail: {}, target: target(w.org) }),
    ]);
    const pulled = w.client.calls
      .map((call) => new URL(call.target, 'https://h'))
      .filter((url) => url.searchParams.get('kinds') === 'milestone.profile')
      .map((url) => [url.pathname, url.searchParams.get('ref')]);
    expect(pulled.sort()).toEqual(
      [
        [`/v1/scopes/${w.org}/events`, M1],
        [`/v1/scopes/${w.research}/events`, M1],
      ].sort(),
    );
  });

  it('pulls nothing of milestones while the hub has them off', async () => {
    const w = await boardWorld({ member: true });
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    setConfig(w.store, config(false));
    await pullNames(w.context, [
      row('milestone.reached', { org_id: w.org, target: { kind: 'milestone', org: w.org, milestone: M1 } }),
    ]);
    const kinds = w.client.calls.map((call) => new URL(call.target, 'https://h').searchParams.get('kinds'));
    expect(kinds).not.toContain('milestone.profile');
  });
});
