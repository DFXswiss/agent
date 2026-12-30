// The start of light checks in the web client (pull-request-records.md, "The comments end";
// contracts/changes/CI-START.md): the switch, the calls it makes - only the hub's routes, never GitHub -, the head it
// asks for and never another one, the names it checks before anything is sent, and the reasons of the hub's refusals.
import { describe, expect, it } from 'vitest';
import { listStarts, START_WAITS, startChecks, startErrorReason } from '../../../src/core/cistart/api';
import type { PlatformConfig } from '../../../src/core/config/check';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import { ciStartOn } from '../../../src/core/work/features';
import { FakeClient } from '../tasks/world';

const WG = '0193002d-0000-7000-8000-000000000002';
const ID = '0193002d-0000-7000-8000-000000000004';
const PERSON = '0193002d-0000-7000-8000-000000000003';
const HEAD = 'a'.repeat(40);
const TIME = '2026-12-23T18:00:00.000Z';
const PATH = `POST /v1/workgroups/${WG}/ci-starts`;

const start = (changes: Record<string, unknown> = {}) => ({
  id: ID,
  repo: 'dfxswiss/agent',
  number: 42,
  head_sha: HEAD,
  checks: [],
  actor_id: PERSON,
  state: 'open',
  reason: null,
  created_at: TIME,
  ended_at: null,
  device_id: null,
  ...changes,
});

const context = (client: FakeClient) => ({ client }) as unknown as Parameters<typeof startChecks>[0];
const onlyHub = (client: FakeClient) => client.calls.every((call) => call.target.startsWith('/v1/'));

describe('the switch', () => {
  it('is on only while the hub publishes it true', () => {
    const store = createStore();
    expect(ciStartOn(store.getState())).toBe(false);
    setConfig(store, { features: { ci_start_action: true } } as unknown as PlatformConfig);
    expect(ciStartOn(store.getState())).toBe(true);
    setConfig(store, { features: { ci_start_action: 'true' } } as unknown as PlatformConfig);
    expect(ciStartOn(store.getState())).toBe(false);
    setConfig(store, { features: { ci_start_action: false } } as unknown as PlatformConfig);
    expect(ciStartOn(store.getState())).toBe(false);
  });
});

describe('a start', () => {
  it('asks the hub for exactly the head it keeps', async () => {
    const client = new FakeClient();
    client.on(PATH, () => start({ checks: ['e2e'] }));
    const made = await startChecks(context(client), WG, 'DFXswiss/agent', 42, HEAD, ['e2e']);
    expect(made.checks).toEqual(['e2e']);
    expect(made.state).toBe('open');
    expect(client.of(PATH)[0]!.body).toEqual({ repo: 'dfxswiss/agent', number: 42, head_sha: HEAD, checks: ['e2e'] });
    expect(onlyHub(client)).toBe(true);
  });

  it('never takes an answer of another head as the start', async () => {
    const client = new FakeClient();
    client.on(PATH, () => start({ head_sha: 'b'.repeat(40) }));
    await expect(startChecks(context(client), WG, 'dfxswiss/agent', 42, HEAD, ['lint'])).rejects.toThrow(
      'unavailable',
    );
  });

  it('checks the head and the names before anything is sent', async () => {
    const client = new FakeClient();
    const refused: [string, string[]][] = [
      ['nothex', ['lint']],
      [HEAD, ['Bad Name']],
      [HEAD, []], // it once meant every heavy check, and none runs in the CI
      [HEAD, Array.from({ length: 21 }, (_, index) => `lint-${index}`)],
    ];
    for (const [head, names] of refused) {
      await expect(startChecks(context(client), WG, 'dfxswiss/agent', 42, head, names)).rejects.toThrow(
        'request_invalid',
      );
    }
    expect(client.calls).toEqual([]);
  });

  it('names the reason of a refusal', () => {
    for (const reason of ['not_open', 'not_the_head', 'review1_missing', 'duplicate']) {
      expect(startErrorReason(new HubError('conflict', 409, { reason }))).toBe(reason);
    }
    expect(startErrorReason(new HubError('forbidden', 403))).toBe('forbidden');
    expect(startErrorReason(new HubError('mode_needs_instruction', 403))).toBe('mode_needs_instruction');
    expect(startErrorReason(new HubError('not_found', 404))).toBeNull();
    expect(startErrorReason(new Error('x'))).toBeNull();
    // a conflict without a reason the client could word
    for (const detail of [undefined, { reason: 7 }, { reason: 'Not a code' }]) {
      expect(startErrorReason(new HubError('conflict', 409, detail))).toBeNull();
    }
  });
});

describe('the list', () => {
  it('reads the starts with their state and refuses an answer out of form', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => ({
      starts: [start({ state: 'refused', reason: 'unknown_check', ended_at: TIME, device_id: PERSON }), start()],
      cut: false,
    }));
    const found = await listStarts(context(client), WG, 'DFXswiss/agent', 42, 5);
    expect(found.starts.map((item) => [item.state, item.reason])).toEqual([
      ['refused', 'unknown_check'],
      ['open', null],
    ]);
    expect(client.calls[0]!.target).toBe(`/v1/workgroups/${WG}/ci-starts?repo=dfxswiss%2Fagent&number=42&limit=5`);
    client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => ({ starts: [start({ state: 'other' })], cut: false }));
    await expect(listStarts(context(client), WG, 'dfxswiss/agent', 42, 5)).rejects.toThrow('unavailable');
  });

  it('says what an open start waits for, and nothing it has no words for', async () => {
    const client = new FakeClient();
    const waits = async (changes: Record<string, unknown>) => {
      client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => ({ starts: [start(changes)], cut: false }));
      return (await listStarts(context(client), WG, 'dfxswiss/agent', 42, 5)).starts[0]!.waiting;
    };
    for (const code of START_WAITS) expect(await waits({ waiting: code })).toBe(code);
    expect(await waits({ waiting: 'head_not_synced', state: 'taken' })).toBeNull();
    for (const waiting of [undefined, null, 7, 'other']) expect(await waits({ waiting })).toBeNull();
  });

  it('refuses an answer or a start with one field out of form', async () => {
    const client = new FakeClient();
    const one = (changes: Record<string, unknown>) => ({ starts: [start(changes)], cut: false });
    for (const answer of [
      null,
      { starts: 'none', cut: false },
      { starts: [], cut: 0 },
      { starts: [null], cut: false },
      one({ id: 7 }),
      one({ head_sha: 7 }),
      one({ head_sha: 'nothex' }),
      one({ checks: 'e2e' }),
      one({ checks: [7] }),
      one({ actor_id: 7 }),
      one({ created_at: null }),
      one({ state: 7 }),
      one({ reason: 7 }),
      one({ ended_at: 7 }),
    ]) {
      client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => answer);
      await expect(listStarts(context(client), WG, 'dfxswiss/agent', 42, 5)).rejects.toThrow('unavailable');
    }
  });

  it("names the hub's number of the starts, and none when the answer has no valid one", async () => {
    const client = new FakeClient();
    for (const [answered, total] of [
      [12, 12],
      [10_001, 10_001],
      [undefined, null],
      ['12', null],
    ] as const) {
      const counted = answered === undefined ? {} : { total: answered };
      client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => ({ starts: [start()], cut: true, ...counted }));
      expect((await listStarts(context(client), WG, 'dfxswiss/agent', 42, 5)).total).toBe(total);
    }
  });

  it('reads a start the hub ordered itself, which has no actor', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => ({ starts: [start({ actor_id: null })], cut: false }));
    const page = await listStarts(context(client), WG, 'dfxswiss/agent', 42, 5);
    expect(page.starts.map((item) => item.actorId)).toEqual([null]);
  });

  it('reads the states the hub derives of an open start and asks for the page before a start', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/workgroups/${WG}/ci-starts`, () => ({
      starts: [start({ state: 'not_the_head' }), start({ state: 'not_open' }), start({ state: 'expired' })],
      cut: true,
    }));
    const found = await listStarts(context(client), WG, 'dfxswiss/agent', 42, 5, ID);
    expect(found.starts.map((item) => item.state)).toEqual(['not_the_head', 'not_open', 'expired']);
    expect(found.cut).toBe(true);
    const query = `repo=dfxswiss%2Fagent&number=42&limit=5&before=${ID}`;
    expect(client.calls[0]!.target).toBe(`/v1/workgroups/${WG}/ci-starts?${query}`);
    expect(onlyHub(client)).toBe(true);
  });
});
