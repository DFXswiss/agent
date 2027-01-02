// Waiting for device responses: pulls at start, on `device_response` frames and on the fallback timer, one read at a
// time, stops when the flow ended, reports failed reads and writes nothing after a sign-out.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { applyFrame, frameHandlers } from '../../../src/core/net/frames';
import type { PreparedRequest, RequestView } from '../../../src/core/requests/client';
import { ended, FALLBACK_READS_PER_MINUTE, POLL_MS, tickEvery, watchRequest } from '../../../src/core/requests/watch';
import { noteResponse } from '../../../src/core/store/slices/requests';
import { taskWorld } from '../tasks/world';

const ID = '0190f000-0000-7000-8000-0000000000e1';
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const prepared = {
  id: ID,
  kind: 'github.connect',
  follows: '',
  device: { device: DEVICE, kem: '', sig: '' },
  envelope: { header: {}, ct: '', sig: '' },
} as PreparedRequest;

const view = (state: string, responses: unknown[] = []) => ({
  request_id: ID,
  kind: 'github.connect',
  device_id: DEVICE,
  state,
  created_at: '2026-11-21T12:00:00.000Z',
  expires_at: '2026-11-21T12:15:00.000Z',
  responses,
});

function manualTimer() {
  const ticks: (() => void)[] = [];
  return {
    ticks,
    stopped: vi.fn(),
    timer: { start: (tick: () => void) => (ticks.push(tick), 7), stop: (handle: unknown) => void handle },
  };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

describe('watchRequest', () => {
  it('reads at start, on frames and on ticks until the hub ends the request', async () => {
    const t = await taskWorld();
    const answers = [view('pending'), view('delivered'), view('expired')];
    t.client.on(`GET /v1/device-requests/${ID}`, () => answers.shift() ?? view('expired'));
    const seen: string[] = [];
    const m = manualTimer();
    const stop = vi.fn();
    const timer = { ...m.timer, stop };
    watchRequest(t.context, prepared, { onView: (v) => seen.push(v.state), timer });
    await settle();
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 1 }, 0, frameHandlers());
    await settle();
    m.ticks[0]!();
    await settle();
    expect(seen).toEqual(['pending', 'delivered', 'expired']);
    expect(stop).toHaveBeenCalledWith(7);
    m.ticks[0]!();
    await settle();
    expect(seen).toHaveLength(3);
  });

  it('reads the first place and the end of a wait, and shows each place between as the frame names it', async () => {
    const t = await taskWorld();
    const since = '2026-11-21T12:00:00.000Z';
    const answers: unknown[] = [view('pending'), { ...view('pending'), waits: { since, place: 9 } }];
    t.client.on(`GET /v1/device-requests/${ID}`, () => answers.shift() ?? { ...view('pending'), waits: null });
    const reads = () => t.client.of(`GET /v1/device-requests/${ID}`).length;
    const seen: (number | null)[] = [];
    const stop = watchRequest(t.context, prepared, {
      onView: (v) => seen.push(v.waits?.place ?? null),
      timer: manualTimer().timer,
    });
    await settle();
    expect([reads(), seen]).toEqual([1, [null]]);
    for (const [place, read, places] of [
      [9, 2, [null, 9]], // the first place: since when it waits comes with the read
      [9, 2, [null, 9]],
      [8, 2, [null, 9, 8]],
      [1, 2, [null, 9, 8, 1]],
      [0, 3, [null, 9, 8, 1, null]], // it waits no more
    ] as const) {
      applyFrame(t.store, 'device_response', { request_id: ID, seq: 0, place }, 0, frameHandlers());
      await settle();
      expect([reads(), seen]).toEqual([read, places]);
    }
    stop();
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 1, place: 2 }, 0, frameHandlers());
    await settle();
    expect(reads()).toBe(3);
  });

  it('reads once more for a place that comes while a read runs', async () => {
    const t = await taskWorld();
    const waits = { since: '2026-11-21T12:00:00.000Z', place: 2 };
    let release: () => void = () => undefined;
    let calls = 0;
    t.client.on(`GET /v1/device-requests/${ID}`, async () => {
      calls += 1;
      if (calls === 1) await new Promise<void>((resolve) => (release = resolve));
      return { ...view('pending'), waits };
    });
    const stop = watchRequest(t.context, prepared, { onView: () => undefined, timer: manualTimer().timer });
    await settle();
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 0, place: 1 }, 0, frameHandlers());
    release();
    await settle();
    await settle();
    expect(calls).toBe(2);
    stop();
  });

  it('runs one read at a time and repeats once for reads asked meanwhile', async () => {
    const t = await taskWorld();
    let release: () => void = () => undefined;
    let calls = 0;
    t.client.on(`GET /v1/device-requests/${ID}`, async () => {
      calls += 1;
      if (calls === 1) await new Promise<void>((resolve) => (release = resolve));
      return view('pending');
    });
    const m = manualTimer();
    const seen: string[] = [];
    const stop = watchRequest(t.context, prepared, { onView: (v) => seen.push(v.state), timer: m.timer });
    await settle();
    m.ticks[0]!();
    m.ticks[0]!();
    release();
    await settle();
    await settle();
    expect(calls).toBe(2);
    stop();
    stop();
    m.ticks[0]!();
    await settle();
    expect(calls).toBe(2);
  });

  it('reports failed reads and keeps watching; nothing after a sign-out or a stop', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on(`GET /v1/device-requests/${ID}`, () => {
      if (fail) throw new HubError('rate_limited', 429);
      return view('pending');
    });
    const m = manualTimer();
    const errors: string[] = [];
    const seen: string[] = [];
    const stop = watchRequest(t.context, prepared, {
      onView: (v) => seen.push(v.state),
      onError: (code) => errors.push(code),
      timer: m.timer,
    });
    await settle();
    expect(errors).toEqual(['rate_limited']);
    fail = false;
    t.store.reset();
    m.ticks[0]!();
    await settle();
    expect(seen).toEqual([]);
    stop();
    // a failure after the stop is not reported, and without onError nothing breaks
    fail = true;
    const other = watchRequest(t.context, prepared, { onView: () => undefined, timer: m.timer });
    await settle();
    other();
    const late = watchRequest(t.context, prepared, {
      onView: () => undefined,
      onError: (c) => errors.push(c),
      timer: m.timer,
    });
    late();
    await settle();
    expect(errors).toEqual(['rate_limited']);
  });

  it('uses the interval timer by default', async () => {
    vi.useFakeTimers();
    try {
      const t = await taskWorld();
      t.client.on(`GET /v1/device-requests/${ID}`, () => view('pending'));
      const stop = watchRequest(t.context, prepared, { onView: () => undefined, pollMs: 400 });
      await vi.advanceTimersByTimeAsync(900);
      expect(t.client.of(`GET /v1/device-requests/${ID}`)).toHaveLength(3);
      stop();
      await vi.advanceTimersByTimeAsync(900);
      expect(t.client.of(`GET /v1/device-requests/${ID}`)).toHaveLength(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the fallback reads of all open watches within the budget: 200 logins of one batch', async () => {
    // 2026-12-04: "add several" follows up to 200 logins; every 3 s each would be 4000 reads a minute
    expect(FALLBACK_READS_PER_MINUTE).toBe(150);
    expect([1, 7, 8, 200].map((open) => tickEvery(open, POLL_MS))).toEqual([1, 1, 2, 27]);
    expect((200 * 60_000) / (tickEvery(200, POLL_MS) * POLL_MS)).toBeLessThanOrEqual(FALLBACK_READS_PER_MINUTE);
    const t = await taskWorld();
    t.client.on(`GET /v1/device-requests/${ID}`, () => view('pending'));
    const reads = () => t.client.of(`GET /v1/device-requests/${ID}`).length;
    const m = manualTimer();
    const open = () => watchRequest(t.context, prepared, { onView: () => undefined, timer: m.timer });
    const stops = Array.from({ length: 8 }, open);
    await settle();
    expect(reads()).toBe(8); // each reads once at start
    // 8 open: every second tick reads
    m.ticks[0]!();
    await settle();
    expect(reads()).toBe(8);
    m.ticks[0]!();
    await settle();
    expect(reads()).toBe(9);
    // one left: every tick again; a stopped watch counts no more, also when stopped twice
    for (const stop of stops.slice(1)) stop();
    stops[1]!();
    m.ticks[0]!();
    await settle();
    expect(reads()).toBe(10);
    // a growing seq is read at once, whatever the budget
    stops[0]!();
    const again = Array.from({ length: 16 }, open);
    await settle();
    const before = reads();
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 1 }, 0, frameHandlers());
    await settle();
    expect(reads()).toBe(before + 16);
    for (const stop of again) stop();
  });
});

describe('ended', () => {
  it('is over on an ending hub state or a final verified response', () => {
    const base: RequestView = { id: ID, state: 'delivered', expiresAt: 0, responses: [] };
    expect(ended(base)).toBe(false);
    expect(ended({ ...base, state: 'answered' })).toBe(true);
    expect(ended({ ...base, responses: [{ seq: 1, status: 'unverifiable', code: 'x' }] })).toBe(false);
    expect(
      ended({ ...base, responses: [{ seq: 1, status: 'verified', final: true, at: 0, body: { step: 'done' } }] }),
    ).toBe(true);
  });
});

describe('requests slice', () => {
  it('keeps the newest announced seq and ignores malformed frames', async () => {
    const t = await taskWorld();
    noteResponse(t.store, ID, 2);
    noteResponse(t.store, ID, 1);
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 'x' }, 0, frameHandlers());
    applyFrame(t.store, 'device_response', null, 0, frameHandlers());
    expect(t.store.getState().requests.seqs).toEqual({ [ID]: 2 });
  });

  it('keeps the place a frame names and ignores a malformed one', async () => {
    const t = await taskWorld();
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 0, place: 3 }, 0, frameHandlers());
    applyFrame(t.store, 'device_response', { request_id: ID, seq: 1, place: 'x' }, 0, frameHandlers());
    expect(t.store.getState().requests).toMatchObject({ seqs: { [ID]: 1 }, places: { [ID]: 3 } });
  });
});
