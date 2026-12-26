// Newest-first pages of a scope's events (ADR-086 section 2): the `before` request, its checks, and the old-hub
// fallback (one repeat without `before`, remembered per client, then bounded ascending windows).
import { describe, expect, it } from 'vitest';
import {
  eventsBefore,
  eventsTarget,
  lacksBefore,
  NEWEST,
  OLD_SPAN,
  OLD_WINDOWS,
  PAGE_CT,
  PAGE_MAX,
} from '../../../src/core/net/pages';
import { HubError } from '../../../src/core/net/signedFetch';

const item = (seq: number) => ({ scope_seq: seq, received_at: null, event: { header: {} } });

/** A hub of `seqs` that matches the query; `old` refuses `before` like a hub before ADR-086. */
class Hub {
  readonly targets: string[] = [];
  constructor(
    readonly seqs: number[],
    public head: number,
    readonly old = false,
  ) {}

  request = async (_method: string, target: string): Promise<unknown> => {
    this.targets.push(target);
    const params = new URL(target, 'https://hub.example').searchParams;
    const limit = Number(params.get('limit'));
    if (params.has('before')) {
      if (this.old) throw new HubError('request_invalid', 400);
      const before = Number(params.get('before'));
      const found = this.seqs.filter((seq) => seq < before).sort((a, b) => b - a);
      const page = found.slice(0, limit);
      // the hub's newest-first shape (KOR-44): `next_after` stays (null), `next_before` names the older page
      return {
        events: page.map(item),
        next_after: null,
        next_before: found.length > page.length ? page.at(-1)! : null,
        head: this.head,
      };
    }
    const after = Number(params.get('after'));
    const found = this.seqs.filter((seq) => seq > after).sort((a, b) => a - b);
    const page = found.slice(0, limit);
    return { events: page.map(item), next_after: found.length > page.length ? page.at(-1)! : null, head: this.head };
  };
}

const seqsOf = (page: { events: { scope_seq: number }[] }) => page.events.map((event) => event.scope_seq);

describe('eventsBefore', () => {
  it('builds the targets of both directions with every filter', () => {
    expect(eventsTarget('s 1', { kinds: ['a', 'b'], task: 't', session: 's', ref: 'r' }, { before: 9 }, 50)).toBe(
      '/v1/scopes/s%201/events?before=9&limit=50&kinds=a%2Cb&task=t&session=s&ref=r',
    );
    expect(eventsTarget('s', {}, { after: 3 }, 1000)).toBe('/v1/scopes/s/events?after=3&limit=1000');
  });

  it('reads the newest page and older ones, ascending, below `before`', async () => {
    const hub = new Hub([1, 2, 3, 4, 5], 5);
    const newest = await eventsBefore(hub, 'wg', {}, undefined, 2);
    expect([seqsOf(newest), newest.nextBefore, newest.head]).toEqual([[4, 5], 4, 5]);
    const older = await eventsBefore(hub, 'wg', {}, 4, 2);
    expect([seqsOf(older), older.nextBefore]).toEqual([[2, 3], 2]);
    expect(hub.targets[0]).toBe(eventsTarget('wg', {}, { before: NEWEST }, 2));
    expect(lacksBefore(hub)).toBe(false);
    // a hub's event at or above `before` is not taken; a missing head is 0
    const odd = {
      request: async () => ({ events: [item(7), { ...item(3), received_at: undefined }], next_before: null }),
    };
    const page = await eventsBefore(odd, 'wg', {}, 5);
    expect([seqsOf(page), page.head, page.events[0]!.received_at]).toEqual([[3], 0, null]);
  });

  it('refuses malformed answers and passes other errors on', async () => {
    for (const body of [
      null,
      { events: 'x', next_before: null },
      { events: [{ scope_seq: -1, event: {} }], next_before: null },
      { events: [{ scope_seq: 1, received_at: 1, event: {} }], next_before: null },
      { events: [{ scope_seq: 1, received_at: null, event: 'x' }], next_before: null },
      { events: [], next_before: 'x' },
      { events: [] },
    ]) {
      await expect(eventsBefore({ request: async () => body }, 'wg', {})).rejects.toMatchObject({
        code: 'unavailable',
      });
    }
    const failing = {
      request: async () => {
        throw new HubError('forbidden', 403);
      },
    };
    await expect(eventsBefore(failing, 'wg', {})).rejects.toMatchObject({ code: 'forbidden' });
    expect(lacksBefore(failing)).toBe(false);
  });

  it('on an old hub repeats once without `before`, remembers it and reads a small scope in one page', async () => {
    const hub = new Hub([1, 2, 3], 3, true);
    const page = await eventsBefore(hub, 'wg', { kinds: ['prompt'] }, NEWEST, 2);
    expect([seqsOf(page), page.nextBefore, page.head]).toEqual([[2, 3], 2, 3]);
    expect(hub.targets).toEqual([
      eventsTarget('wg', { kinds: ['prompt'] }, { before: NEWEST }, 2),
      // one event without `before`: the hub knows the query itself, so it lacks `before`
      eventsTarget('wg', { kinds: ['prompt'] }, { after: 0 }, 1),
      eventsTarget('wg', { kinds: ['prompt'] }, { after: 0 }, PAGE_MAX),
    ]);
    expect(lacksBefore(hub)).toBe(true);
    const rest = await eventsBefore(hub, 'wg', { kinds: ['prompt'] }, 2, 2);
    expect([seqsOf(rest), rest.nextBefore]).toEqual([[1], null]);
    expect(hub.targets[3]).toBe(eventsTarget('wg', { kinds: ['prompt'] }, { after: 0 }, PAGE_MAX));
  });

  it('passes on a refusal of the query itself and keeps the hub one with `before`', async () => {
    // a newer kind the hub does not know: refused with and without `before` (ADR-455 section 9)
    const targets: string[] = [];
    const refusing = {
      request: async (_method: string, target: string) => {
        targets.push(target);
        throw new HubError('request_invalid', 400);
      },
    };
    await expect(eventsBefore(refusing, 'org', { kinds: ['label.profile'] })).rejects.toMatchObject({
      code: 'request_invalid',
    });
    expect(targets).toHaveLength(2);
    expect(lacksBefore(refusing)).toBe(false);
    // the probe failing otherwise (the hub unreachable for it): that failure is passed on, and the hub is not taken
    // for one without `before` – the next read asks with `before` again
    let calls = 0;
    const flaky = {
      request: async () => {
        calls += 1;
        if (calls === 2) throw new HubError('unavailable', 503);
        if (calls === 1) throw new HubError('request_invalid', 400);
        return { events: [], next_before: null, head: 0 };
      },
    };
    await expect(eventsBefore(flaky, 'org', {})).rejects.toMatchObject({ code: 'unavailable' });
    expect(lacksBefore(flaky)).toBe(false);
    expect((await eventsBefore(flaky, 'org', {})).nextBefore).toBeNull();
    expect(lacksBefore(flaky)).toBe(false);
    // a probe the hub answers shows the lack
    let tries = 0;
    const old = {
      request: async () => {
        tries += 1;
        if (tries === 1) throw new HubError('request_invalid', 400);
        return { events: [], next_after: null, head: 0 };
      },
    };
    await eventsBefore(old, 'org', {});
    expect(lacksBefore(old)).toBe(true);
  });

  it('reads on behind a page the hub ended early (`short`) until it holds `limit` events', async () => {
    const targets: string[] = [];
    // a hub that serves at most three events a request, newest first (ADR-1191), of the seqs 1 to 20
    const early = (ct: string) => ({
      request: async (_method: string, target: string) => {
        targets.push(target);
        const params = new URL(target, 'https://hub.example').searchParams;
        const limit = Number(params.get('limit'));
        const newest = Math.min(Number(params.get('before')) - 1, 20);
        const count = Math.min(limit, 3, newest);
        const events = Array.from({ length: count }, (_, i) => ({
          scope_seq: newest - i,
          received_at: null,
          event: { header: {}, ct },
        }));
        const last = newest - count + 1;
        const further = last > 1;
        const head = 20 + targets.length;
        return { events, next_before: further ? last : null, head, ...(further && count < limit && { short: true }) };
      },
    });
    const page = await eventsBefore(early('c'), 'wg', { kinds: ['prompt'] }, NEWEST, 8);
    expect(seqsOf(page)).toEqual([13, 14, 15, 16, 17, 18, 19, 20]);
    expect(page).toMatchObject({ nextBefore: 13, head: 21 });
    expect(targets.map((target) => target.split('?')[1])).toEqual([
      `before=${NEWEST}&limit=8&kinds=prompt`,
      'before=18&limit=5&kinds=prompt',
      'before=15&limit=2&kinds=prompt',
    ]);
    // to the start of the content: fewer than `limit`, nothing older
    const whole = await eventsBefore(early('c'), 'wg', {}, NEWEST, 100);
    expect(whole.events).toHaveLength(20);
    expect(whole.nextBefore).toBeNull();
    // large content: the page is not read on past `PAGE_CT`, the caller goes on behind it
    targets.length = 0;
    const large = await eventsBefore(early('c'.repeat(PAGE_CT / 4)), 'wg', {}, NEWEST, 100);
    expect(seqsOf(large)).toEqual([15, 16, 17, 18, 19, 20]);
    expect(large.nextBefore).toBe(15);
    expect(targets).toHaveLength(2);
  });

  it('refuses a page that leads no further back', async () => {
    const looping = { request: async () => ({ events: [item(4)], next_before: 5 }) };
    await expect(eventsBefore(looping, 'wg', {}, 5)).rejects.toMatchObject({ code: 'unavailable' });
    const below = { request: async () => ({ events: [item(4)], next_before: 4 }) };
    expect((await eventsBefore(below, 'wg', {}, 5)).nextBefore).toBe(4);
  });

  it('on an old hub reads a large scope in bounded windows below `before`', async () => {
    const seqs = Array.from({ length: 6000 }, (_, i) => i + 1);
    const hub = new Hub(seqs, 6000, true);
    const page = await eventsBefore(hub, 'wg', {}, NEWEST, 200);
    expect(seqsOf(page)).toEqual(seqs.slice(-200));
    expect(page.nextBefore).toBe(5801);
    // more than `limit` in the window: the oldest kept event is the next `before`; requests stay bounded
    expect(hub.targets.length).toBeLessThanOrEqual(2 + Math.ceil(OLD_SPAN / PAGE_MAX) + 1);
    // a sparse query: the window is widened at most OLD_WINDOWS times while it holds fewer than `limit` events
    const early = Array.from({ length: 1001 }, (_, i) => i + 1);
    const sparse = new Hub(early, 20_000, true);
    // content far below the head (beyond OLD_WINDOWS windows): the newest match is searched by halves, the page is
    // not empty
    const found = await eventsBefore(sparse, 'wg', { task: 't' }, NEWEST, 200);
    expect([seqsOf(found), found.nextBefore]).toEqual([early.slice(-200), 802]);
    expect(sparse.targets.length).toBeLessThanOrEqual(2 + OLD_WINDOWS + 1 + 20 + 1);
    expect(sparse.targets.filter((target) => target.includes('limit=1&')).length).toBeGreaterThan(1);
    const older = await eventsBefore(sparse, 'wg', { task: 't' }, found.nextBefore!, 200);
    expect([seqsOf(older), older.nextBefore]).toEqual([early.slice(601, 801), 602]);
    // a window reaching the start ends with nothing older; a page beyond `before` ends a window
    const whole = await eventsBefore(new Hub(early, 1001, true), 'wg', {}, NEWEST, 1500);
    expect([seqsOf(whole).length, whole.nextBefore]).toEqual([1001, null]);
    const middle = await eventsBefore(new Hub(seqs.slice(0, 3000), 3000, true), 'wg', {}, 1500, 200);
    expect([seqsOf(middle)[0], seqsOf(middle).at(-1), middle.nextBefore]).toEqual([1300, 1499, 1300]);
    const first = await eventsBefore(new Hub(seqs, 6000, true), 'wg', {}, 1, 200);
    expect([seqsOf(first), first.nextBefore]).toEqual([[], null]);
  });

  it('on an old hub keeps the head per client and scope: the newest page reads only what lies above it', async () => {
    const hub = new Hub([1, 2, 3], 3, true);
    await eventsBefore(hub, 'wg', {}, NEWEST, 2);
    hub.seqs.push(4, 5);
    hub.head = 5;
    const newest = await eventsBefore(hub, 'wg', {}, NEWEST, 2);
    expect([seqsOf(newest), newest.nextBefore, newest.head]).toEqual([[4, 5], 4, 5]);
    expect(hub.targets.at(-1)).toBe(eventsTarget('wg', {}, { after: 3 }, PAGE_MAX));
    const wider = await eventsBefore(hub, 'wg', {}, NEWEST, 3);
    expect([seqsOf(wider), wider.nextBefore]).toEqual([[3, 4, 5], 3]);
    expect(hub.targets.slice(-2)).toEqual([
      eventsTarget('wg', {}, { after: 5 }, PAGE_MAX),
      eventsTarget('wg', {}, { after: 0 }, PAGE_MAX),
    ]);
    // an older page needs no head: no request beyond its windows
    const count = hub.targets.length;
    const older = await eventsBefore(hub, 'wg', {}, 3, 2);
    expect([seqsOf(older), older.nextBefore, older.head, hub.targets.length]).toEqual([[1, 2], null, 5, count + 1]);
    // another scope of the same hub starts without a head
    const other = await eventsBefore(hub, 'other', {}, 3, 2);
    expect(other.head).toBe(0);
  });

  it('on an old hub narrows the search below the windows down to the newest match', async () => {
    const hub = new Hub([1, 7000], 20_000, true);
    const page = await eventsBefore(hub, 'wg', {}, 20_001, 200);
    // the windows read on from the match found until the page is full or the scope's start is reached
    expect([seqsOf(page), page.nextBefore]).toEqual([[1, 7000], null]);
  });

  it('on an old hub ends with nothing older when the search below the windows finds no match', async () => {
    for (const seqs of [[], [13_000]]) {
      const hub = new Hub(seqs, 13_000, true);
      const page = await eventsBefore(hub, 'wg', {}, 12_001, 200);
      expect([seqsOf(page), page.nextBefore]).toEqual([[], null]);
      expect(hub.targets.at(-1)).toBe(eventsTarget('wg', {}, { after: 0 }, 1));
    }
  });

  it('takes an ascending answer to `before` as an old hub that ignored it', async () => {
    const targets: string[] = [];
    const ignoring = {
      request: async (_method: string, target: string) => {
        targets.push(target);
        return { events: [item(2), item(1)], next_after: null, head: 2 };
      },
    };
    const page = await eventsBefore(ignoring, 'wg', {}, NEWEST, 1);
    expect([seqsOf(page), page.nextBefore, targets.length]).toEqual([[2], 2, 1]);
    expect(lacksBefore(ignoring)).toBe(true);
    // an answer without a head: the newest event it holds is the head
    const headless = { request: async () => ({ events: [item(4)], next_after: null }) };
    const all = await eventsBefore(headless, 'wg', {}, NEWEST, 5);
    expect([seqsOf(all), all.head]).toEqual([[4], 4]);
  });

  it('on an old hub refuses malformed ascending pages', async () => {
    for (const body of [
      null,
      { events: 'x', next_after: null, head: 0 },
      { events: [], next_after: 'x', head: 0 },
      { events: [], next_after: null, head: 'x' },
    ]) {
      const client = {
        request: async (_method: string, target: string) => {
          if (target.includes('before=')) throw new HubError('request_invalid', 400);
          return body;
        },
      };
      await expect(eventsBefore(client, 'wg', {})).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});
