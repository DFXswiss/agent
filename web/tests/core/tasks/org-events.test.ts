// ADR-455 (sealed org-scope events): `writeOrgEvent` seals under the org key with the header `ref`, sends, reads the
// event into the store and refuses without identity, log, membership or key; `refEntries` and `newestByRef` group the
// verified entries of a kind by `ref` in `scope_seq` order and stay the same while the scope is unchanged.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { newestByRef, refEntries, refLocked, writeOrgEvent } from '../../../src/core/tasks/org-events';
import { sendErrorCode } from '../../../src/core/tasks/send';
import { type TaskWorld, taskWorld } from './world';

const REF = '0190f000-0000-7000-8000-0000000000c1';
const OTHER = '0190f000-0000-7000-8000-0000000000c2';

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

function entry(
  t: TaskWorld,
  seq: number,
  header: Record<string, unknown>,
  body: unknown,
  status: EventEntry['status'] = 'verified',
): EventEntry {
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status,
    code: status === 'verified' ? null : 'signature_invalid',
    header: status === 'verified' ? { id: `e${seq}`, author: t.me.id, ...header } : null,
    body: status === 'verified' ? body : null,
  };
}

const sentEvent = (t: TaskWorld, index = 0) =>
  (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event as {
    header: Record<string, unknown>;
  };

describe('writeOrgEvent', () => {
  it('seals the body under the org key with the ref, sends it and reads it into the store', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 4 }] }));
    const id = await writeOrgEvent(t.context, t.org, 'label.profile', { name: 'Urgent' });
    const event = sentEvent(t);
    expect(event.header).toMatchObject({
      kind: 'label.profile',
      scope: ORG,
      scope_id: t.org,
      ref: id,
      wg: '',
      task: '',
      author: t.me.id,
    });
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))))).toEqual({
      name: 'Urgent',
    });
    expect(t.ingested).toEqual([{ org: t.org, scope: t.org, items: [{ scope_seq: 4, received_at: null, event }] }]);
    // a given ref is kept
    expect(await writeOrgEvent(t.context, t.org, 'label.profile', { name: 'Later' }, REF)).toBe(REF);
    expect(sentEvent(t, 1).header.ref).toBe(REF);
  });

  it('refuses malformed answers', async () => {
    const t = await taskWorld();
    const bad = [
      'x',
      { results: 'x' },
      { results: [] },
      { results: ['x'] },
      { results: [{ scope_id: 'other', scope_seq: 1 }] },
      { results: [{ scope_id: t.org, scope_seq: 1.5 }] },
    ];
    for (const answer of bad) {
      t.client.on('POST /v1/events', () => answer);
      expect(await rejects(writeOrgEvent(t.context, t.org, 'view.profile', {}))).toBe('unavailable');
    }
    expect(t.ingested).toEqual([]);
  });

  it('refuses without the org key, membership, a usable log or a signed-in identity', async () => {
    const t = await taskWorld();
    const write = () => writeOrgEvent(t.context, t.org, 'view.profile', {});
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
    }));
    expect(await rejects(write())).toBe('epoch_stale');
    const me = t.store.getState().me;
    t.store.update('me', (state) => ({ ...state, userId: '0190f000-0000-7000-8000-0000000000ff' }));
    expect(await rejects(write())).toBe('forbidden');
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    expect(await rejects(write())).toBe('log_empty');
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: 3 });
    expect(await rejects(write())).toBe('log_fork');
    t.store.update('me', (state) => ({ ...state, userId: null }));
    expect(await rejects(write())).toBe('unauthorized');
    t.store.update('me', (state) => ({ ...state, userId: me.userId, identity: null }));
    expect(await rejects(write())).toBe('unauthorized');
    expect(t.client.calls).toEqual([]);
  });

  it('refuses to change a ref whose newest event is locked, as the agent tool does', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 40 }] }));
    const lockedEntry = (seq: number, kind: string, ref: string): EventEntry => ({
      ...entry(t, seq, {}, null),
      status: 'locked',
      code: 'key_missing',
      header: { id: `e${seq}`, author: t.me.id, kind, ref },
    });
    const kinds = {
      'topic.fields': 'definitions_locked',
      'label.profile': 'label_locked',
      'view.profile': 'view_locked',
    };
    let seq = 1;
    for (const [kind, code] of Object.entries(kinds)) {
      putEvents(t.store, t.org, [entry(t, seq, { kind, ref: REF }, { name: 'Old' }), lockedEntry(seq + 1, kind, REF)]);
      seq += 2;
      expect(await rejects(writeOrgEvent(t.context, t.org, kind, { name: 'New' }, REF))).toBe(code);
    }
    // another kind with a locked newest event is refused too
    putEvents(t.store, t.org, [lockedEntry(seq, 'topic.profile', REF)]);
    expect(await rejects(writeOrgEvent(t.context, t.org, 'topic.profile', {}, REF))).toBe('locked');
    expect(t.client.calls).toEqual([]);
    // a newer verified event opens the ref again; another ref and a new one are never locked
    putEvents(t.store, t.org, [entry(t, 30, { kind: 'label.profile', ref: REF }, { name: 'Open' })]);
    expect(await writeOrgEvent(t.context, t.org, 'label.profile', { name: 'New' }, REF)).toBe(REF);
    expect(await writeOrgEvent(t.context, t.org, 'view.profile', { name: 'V' }, OTHER)).toBe(OTHER);
    expect(await writeOrgEvent(t.context, t.org, 'view.profile', { name: 'W' })).not.toBe(REF);
    // an unverifiable event (no header) does not count
    putEvents(t.store, t.org, [entry(t, 50, { kind: 'view.profile', ref: OTHER }, null, 'unverifiable')]);
    expect(await writeOrgEvent(t.context, t.org, 'view.profile', { name: 'V' }, OTHER)).toBe(OTHER);
  });

  it('knows no locked ref in an unknown scope', () => {
    expect(refLocked(undefined, 'view.profile', REF)).toBe(false);
  });
});

describe('refEntries and newestByRef', () => {
  it('groups the verified entries of a kind by ref in scope_seq order', async () => {
    const t = await taskWorld();
    putEvents(t.store, t.org, [
      entry(t, 5, { kind: 'label.profile', ref: REF }, { name: 'Third' }),
      entry(t, 1, { kind: 'label.profile', ref: REF }, { name: 'First' }),
      entry(t, 2, { kind: 'label.profile', ref: OTHER }, { name: 'Other' }),
      entry(t, 3, { kind: 'view.profile', ref: REF }, { name: 'View' }),
      entry(t, 4, { kind: 'label.profile', ref: REF }, null, 'unverifiable'),
    ]);
    const scope = t.store.getState().events[t.org]!;
    const found = refEntries(scope, 'label.profile');
    expect([...found.keys()].sort()).toEqual([REF, OTHER].sort());
    expect(found.get(REF)!.map((item) => item.scopeSeq)).toEqual([1, 5]);
    expect(found.get(OTHER)!.map((item) => item.scopeSeq)).toEqual([2]);
    // memoized per scope and kind
    expect(refEntries(scope, 'label.profile')).toBe(found);
    expect(
      refEntries(scope, 'view.profile')
        .get(REF)!
        .map((item) => item.scopeSeq),
    ).toEqual([3]);
    expect(refEntries(scope, 'topic.fields').size).toBe(0);
    const newest = newestByRef(scope, 'label.profile');
    expect(newest.get(REF)!.body).toEqual({ name: 'Third' });
    expect(newest.get(OTHER)!.body).toEqual({ name: 'Other' });
    expect(newestByRef(scope, 'label.profile')).toBe(newest);
    // a changed scope is read again
    putEvents(t.store, t.org, [entry(t, 6, { kind: 'label.profile', ref: OTHER }, { name: 'Renamed' })]);
    const changed = t.store.getState().events[t.org]!;
    expect(changed).not.toBe(scope);
    expect(newestByRef(changed, 'label.profile').get(OTHER)!.body).toEqual({ name: 'Renamed' });
  });
});
