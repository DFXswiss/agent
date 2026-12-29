// ADR-455 (sealed org-scope events): `writeOrgEvent` seals under the org key with the header `ref`, sends, reads the
// event into the store and refuses without identity, log, membership or key; `refEntries` and `newestByRef` group the
// verified entries of a kind by `ref` in `scope_seq` order and stay the same while the scope is unchanged.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { eventsTarget, NEWEST, PAGE_MAX } from '../../../src/core/net/pages';
import { HubError } from '../../../src/core/net/signedFetch';
import { type EventEntry, MAX_EVENTS, putEvents } from '../../../src/core/store/slices/events';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import {
  changeOrgEvent,
  loadKindToStart,
  newestByRef,
  readRefs,
  readRefToStart,
  refEntries,
  readToStart,
  refLocked,
  writeOrgEvent,
} from '../../../src/core/tasks/org-events';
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
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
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
    // a new ref reads nothing first
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toHaveLength(0);
    // a given ref is kept, after its newest event was read from the hub
    expect(await writeOrgEvent(t.context, t.org, 'label.profile', { name: 'Later' }, REF)).toBe(REF);
    expect(sentEvent(t, 1).header.ref).toBe(REF);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toBe(
      eventsTarget(t.org, { kinds: ['label.profile'], ref: REF }, { before: NEWEST }, PAGE_MAX),
    );
  });

  it('reads each ref with the ref filter until its newest event was met or the start is reached (readRefs)', async () => {
    const t = await taskWorld({ member: true });
    const stored = (seq: number, ref: string) => ({ scope_seq: seq, received_at: null, event: { header: { ref } } });
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      targets.push(target);
      const params = new URL(target, 'http://hub').searchParams;
      if (params.get('ref') === OTHER) return { events: [stored(9, OTHER)], next_before: 9 };
      if (params.get('ref') !== REF) return { events: [], next_before: null };
      // an empty first page that leads further back: the newest event is on the next page
      return params.get('before') === '8'
        ? { events: [stored(5, REF), stored(6, REF)], next_before: 5 }
        : { events: [], next_before: 8 };
    });
    putEvents(t.store, t.org, [
      entry(t, 9, { kind: 'view.profile', ref: OTHER }, {}),
      entry(t, 6, { kind: 'view.profile', ref: REF }, {}),
      entry(t, 5, { kind: 'view.profile', ref: REF }, null, 'unverifiable'),
    ]);
    await readRefs(t.context, t.org, 'view.profile', [REF, OTHER, REF]);
    expect(targets).toEqual([
      eventsTarget(t.org, { kinds: ['view.profile'], ref: REF }, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['view.profile'], ref: REF }, { before: 8 }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['view.profile'], ref: OTHER }, { before: NEWEST }, PAGE_MAX),
    ]);
    // a ref without any event: read to the start; no refs: nothing read
    targets.length = 0;
    await readRefs(t.context, t.org, 'view.profile', ['0190f000-0000-7000-8000-0000000000c9']);
    expect(targets).toHaveLength(1);
    targets.length = 0;
    await readRefs(t.context, t.org, 'view.profile', []);
    expect(targets).toEqual([]);
  });

  it('checks the newest event of the first non-empty page when reading a ref to the start', async () => {
    const t = await taskWorld({ member: true });
    const stored = (seq: number) => ({ scope_seq: seq, received_at: null, event: { header: { ref: REF } } });
    const pages = [
      { events: [], next_before: 8 },
      { events: [stored(7)], next_before: 7 },
      { events: [stored(3)], next_before: null },
    ];
    let call = 0;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => pages[call++ % 3]);
    // the newest (7) did not verify; an older verified one (3) does not make the ref known
    putEvents(t.store, t.org, [
      entry(t, 3, { kind: 'view.profile', ref: REF }, {}),
      entry(t, 7, { kind: 'view.profile', ref: REF }, null, 'unverifiable'),
    ]);
    expect(await rejects(readRefToStart(t.context, t.org, 'view.profile', REF))).toBe('view_locked');
    // verified: read on to the start
    call = 0;
    putEvents(t.store, t.org, [entry(t, 7, { kind: 'view.profile', ref: REF }, {})]);
    await readRefToStart(t.context, t.org, 'view.profile', REF);
    expect(call).toBe(3);
  });

  it('refuses to build on a ref whose newest event did not verify', async () => {
    const t = await taskWorld({ member: true });
    const stored = (seq: number, ref: string) => ({ scope_seq: seq, received_at: null, event: { header: { ref } } });
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) =>
      target.includes('ref=')
        ? { events: [stored(4, REF)], next_before: null }
        : { events: [stored(3, REF)], next_before: null },
    );
    // the store holds an older verified version (2) and the newest one did not verify (3, 4: kept as unverifiable)
    putEvents(t.store, t.org, [
      entry(t, 2, { kind: 'label.profile', ref: REF }, { name: 'Bug' }),
      entry(t, 3, { kind: 'label.profile', ref: REF }, null, 'unverifiable'),
      entry(t, 4, { kind: 'label.profile', ref: REF }, null, 'unverifiable'),
    ]);
    expect(await rejects(readRefs(t.context, t.org, 'label.profile', [REF]))).toBe('label_locked');
    expect(await rejects(readRefToStart(t.context, t.org, 'view.profile', REF))).toBe('view_locked');
    expect(await rejects(readRefs(t.context, t.org, 'other.kind', [REF]))).toBe('locked');
    expect(await rejects(readRefToStart(t.context, t.org, 'other.kind', REF))).toBe('locked');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('refuses a change when an empty first page leads to an unverifiable newest event', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 40 }] }));
    const stored = (seq: number) => ({ scope_seq: seq, received_at: null, event: { header: { ref: REF } } });
    for (const read of ['newest', 'all'] as const) {
      let call = 0;
      t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
        call += 1;
        if (call === 1) return { events: [], next_before: 8 };
        return call === 2 ? { events: [stored(6), stored(7)], next_before: 6 } : { events: [], next_before: null };
      });
      // an older verified version (6); the newest one (7) did not verify
      putEvents(t.store, t.org, [
        entry(t, 6, { kind: 'view.profile', ref: REF }, {}),
        { ...entry(t, 7, {}, null, 'unverifiable'), event: { header: { kind: 'view.profile', ref: REF } } },
      ]);
      expect(await rejects(changeOrgEvent(t.context, t.org, 'view.profile', REF, () => ({}), read))).toBe(
        'view_locked',
      );
      expect(call).toBe(2);
    }
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('passes a failed read on and sends nothing', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(writeOrgEvent(t.context, t.org, 'label.profile', { name: 'X' }, REF))).toBe('unavailable');
    // a page that leads no further back is no answer either (never read in a loop)
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: 50 }));
    expect(await rejects(readRefs(t.context, t.org, 'label.profile', [REF]))).toBe('unavailable');
    const lastTwo = () =>
      t.client
        .of(`GET /v1/scopes/${t.org}/events`)
        .slice(-2)
        .map((call) => call.target);
    expect(lastTwo()).toEqual([
      eventsTarget(t.org, { kinds: ['label.profile'], ref: REF }, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['label.profile'], ref: REF }, { before: 50 }, PAGE_MAX),
    ]);
    expect(await rejects(readRefToStart(t.context, t.org, 'view.profile', REF))).toBe('unavailable');
    expect(lastTwo()).toEqual([
      eventsTarget(t.org, { kinds: ['view.profile'], ref: REF }, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['view.profile'], ref: REF }, { before: 50 }, PAGE_MAX),
    ]);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('says the hub does not support a kind of ADR-455 it refuses with kind_not_allowed', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    for (const kind of ['topic.fields', 'label.profile', 'view.profile']) {
      expect(await rejects(writeOrgEvent(t.context, t.org, kind, {}))).toBe('ticketing_unsupported');
    }
    // another kind keeps the hub's code
    expect(await rejects(writeOrgEvent(t.context, t.org, 'topic.profile', {}))).toBe('kind_not_allowed');
  });

  it('says the same of a read whose kind an older hub does not know', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('request_invalid', 400);
    });
    expect(await rejects(readRefs(t.context, t.org, 'label.profile', [REF]))).toBe('ticketing_unsupported');
    // the refusal of a read of any other kind stays the hub's
    expect(await rejects(readRefs(t.context, t.org, 'topic.profile', [REF]))).toBe('request_invalid');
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
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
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
    expect(t.client.of('POST /v1/events')).toEqual([]);
    // a newer verified event opens the ref again; another ref and a new one are never locked
    putEvents(t.store, t.org, [entry(t, 30, { kind: 'label.profile', ref: REF }, { name: 'Open' })]);
    expect(await writeOrgEvent(t.context, t.org, 'label.profile', { name: 'New' }, REF)).toBe(REF);
    expect(await writeOrgEvent(t.context, t.org, 'view.profile', { name: 'V' }, OTHER)).toBe(OTHER);
    expect(await writeOrgEvent(t.context, t.org, 'view.profile', { name: 'W' })).not.toBe(REF);
    // an unverifiable event (no header) does not count
    putEvents(t.store, t.org, [entry(t, 50, { kind: 'view.profile', ref: OTHER }, null, 'unverifiable')]);
    expect(await writeOrgEvent(t.context, t.org, 'view.profile', { name: 'V' }, OTHER)).toBe(OTHER);
    // an unverifiable newest event of the ref (by its unchecked header) leaves the ref unknown, as a locked one
    putEvents(t.store, t.org, [
      { ...entry(t, 60, {}, null, 'unverifiable'), event: { header: { kind: 'view.profile', ref: OTHER } } },
    ]);
    expect(await rejects(writeOrgEvent(t.context, t.org, 'view.profile', { name: 'V' }, OTHER))).toBe('view_locked');
    // a pending entry is not counted
    putEvents(t.store, t.org, [
      { ...entry(t, 70, {}, null, 'pending'), event: { header: { kind: 'view.profile', ref: OTHER } } },
    ]);
    expect(refLocked(t.store.getState().events[t.org], 'view.profile', OTHER)).toBe(true);
  });

  it('shares one read to the start, keeps a failed one as not read, and stops a ref read the store evicts', async () => {
    const t = await taskWorld({ member: true });
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null };
    });
    // a failed read: passed on, the list is not read to the start and says why
    expect(await rejects(loadKindToStart(t.context, t.org, 'label.profile'))).toBe('unavailable');
    expect(readToStart(t.store.getState(), t.org, 'label.profile')).toBe(false);
    // concurrent callers share one read; a kind read to the start is not read again
    fail = false;
    const first = loadKindToStart(t.context, t.org, 'label.profile');
    expect(loadKindToStart(t.context, t.org, 'label.profile')).toBe(first);
    expect(await first).toBe(0);
    const calls = t.client.of(`GET /v1/scopes/${t.org}/events`).length;
    await loadKindToStart(t.context, t.org, 'label.profile');
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toHaveLength(calls);
    expect(readToStart(t.store.getState(), t.org, 'label.profile')).toBe(true);

    // a ref read to the start whose events the store evicts while it runs: it stops and is not read to the start
    const u = await taskWorld({ member: true });
    let page = 0;
    u.client.on(`GET /v1/scopes/${u.org}/events`, () => {
      page += 1;
      if (page === 2) {
        putEvents(
          u.store,
          u.org,
          Array.from({ length: MAX_EVENTS + 1 }, (_, index) => ({
            ...entry(u, 9000 + index, { kind: 'view.profile', ref: REF }, {}),
            event: { header: { id: `e${9000 + index}`, kind: 'view.profile', ref: REF } },
          })),
        );
      }
      return page === 1 ? { events: [], next_before: 9000 } : { events: [], next_before: 50 };
    });
    await readRefToStart(u.context, u.org, 'view.profile', REF);
    expect(page).toBe(2);
    expect(readToStart(u.store.getState(), u.org, 'view.profile', REF)).toBe(false);
  });

  it('reads no ref into the store when the hub answers after a sign-out, and refuses to build on it', async () => {
    const t = await taskWorld({ member: true });
    const stored = { scope_seq: 4, received_at: null, event: { header: { ref: REF } } };
    let pages: unknown = null;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      // a sign-out while the ref is read
      t.store.reset();
      pages = t.store.getState().pages;
      return { events: [stored], next_before: null };
    });
    expect(await rejects(readRefs(t.context, t.org, 'label.profile', [REF]))).toBe('unauthorized');
    expect(t.store.getState().pages).toBe(pages);
    expect(await rejects(readRefToStart(t.context, t.org, 'view.profile', REF))).toBe('unauthorized');
    // neither the loading list, the boundary nor the failure enters the next person's store
    expect(t.store.getState().pages).toBe(pages);
    expect(readToStart(t.store.getState(), t.org, 'view.profile', REF)).toBe(false);
    expect(t.ingested).toEqual([]);
  });

  it('refuses with unauthorized, not as locked, when a sign-out comes while a ref enters the store', async () => {
    const t = await taskWorld({ member: true });
    const stored = { scope_seq: 4, received_at: null, event: { header: { ref: REF } } };
    let pages: unknown = null;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [stored], next_before: null }));
    const signOut = async () => {
      t.store.reset();
      pages = t.store.getState().pages;
    };
    t.context.ingest.mockImplementationOnce(signOut);
    expect(await rejects(readRefs(t.context, t.org, 'label.profile', [REF]))).toBe('unauthorized');
    // read to the start: the failure enters the next person's store neither
    t.context.ingest.mockImplementationOnce(signOut);
    expect(await rejects(readRefToStart(t.context, t.org, 'view.profile', REF))).toBe('unauthorized');
    expect(t.store.getState().pages).toBe(pages);
    expect(t.context.ingest).toHaveBeenCalledTimes(2);
  });

  it('reads nothing in when the next sign-in started the same read to the start before the old page arrived', async () => {
    const t = await taskWorld({ member: true });
    const stored = { scope_seq: 4, received_at: null, event: { header: { ref: REF } } };
    const nextReads: Promise<number>[] = [];
    const releases: (() => void)[] = [];
    let calls = 0;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      calls += 1;
      // the next read's page comes only after the old read ended: until then its list stays at its first boundary
      if (calls > 1) {
        return new Promise((resolve) => releases.push(() => resolve({ events: [], next_before: null })));
      }
      // a sign-out, and the next sign-in starts the same read: its list has the same key and the same boundary
      t.store.reset();
      nextReads.push(loadKindToStart(t.context, t.org, 'label.profile'));
      return { events: [stored], next_before: null };
    });
    expect(await loadKindToStart(t.context, t.org, 'label.profile')).toBe(0);
    await vi.waitFor(() => expect(releases).toHaveLength(1));
    releases[0]!();
    expect(await Promise.all(nextReads)).toEqual([0]);
    expect(t.ingested.flatMap((item) => item.items)).toEqual([]);
    // the next person's read ended as its own
    expect(readToStart(t.store.getState(), t.org, 'label.profile')).toBe(true);
  });

  it('reads no kind to the start into the store when the hub answers after a sign-out', async () => {
    const t = await taskWorld({ member: true });
    const stored = { scope_seq: 4, received_at: null, event: { header: { ref: REF } } };
    let pages: unknown = null;
    let fail = false;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      // a sign-out while the kind is read
      t.store.reset();
      pages = t.store.getState().pages;
      if (fail) throw new HubError('unavailable', 503);
      return { events: [stored], next_before: null };
    });
    expect(await loadKindToStart(t.context, t.org, 'label.profile')).toBe(0);
    expect(t.store.getState().pages).toBe(pages);
    expect(readToStart(t.store.getState(), t.org, 'label.profile')).toBe(false);
    // a failure after the sign-out is passed on and records nothing either
    fail = true;
    expect(await rejects(loadKindToStart(t.context, t.org, 'label.profile'))).toBe('unavailable');
    expect(t.store.getState().pages).toBe(pages);
    expect(t.ingested).toEqual([]);
  });

  it('reads the sent event into no store when the hub answers after a sign-out', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => {
      // a sign-out while the event is sent
      t.store.reset();
      return { results: [{ id: 'x', scope_id: t.org, scope_seq: 4 }] };
    });
    const id = await writeOrgEvent(t.context, t.org, 'label.profile', { name: 'Urgent' });
    expect(sentEvent(t).header.ref).toBe(id);
    expect(t.ingested).toEqual([]);
  });

  it('knows no locked ref in an unknown scope', () => {
    expect(refLocked(undefined, 'view.profile', REF)).toBe(false);
    // an entry without any header names no ref
    const scope = { entries: new Map([[1, { scopeSeq: 1, status: 'unverifiable', event: 'x', header: null }]]) };
    expect(refLocked(scope as never, 'view.profile', REF)).toBe(false);
  });

  it('takes the newest event of a ref by scope_seq, in whatever order the store holds them', async () => {
    const t = await taskWorld();
    putEvents(t.store, t.org, [
      { ...entry(t, 9, {}, null), status: 'locked', code: 'key_missing', header: { kind: 'view.profile', ref: REF } },
      entry(t, 3, { kind: 'view.profile', ref: REF }, {}),
    ]);
    expect(refLocked(t.store.getState().events[t.org], 'view.profile', REF)).toBe(true);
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
