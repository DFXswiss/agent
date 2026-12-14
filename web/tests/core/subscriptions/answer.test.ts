// The checks of the test answers (`answer.ts`): a pair of a list and a summary the hub cannot send is refused, so a stub
// of a test cannot claim one.
import { describe, expect, it } from 'vitest';
import { account, answer, assertHubAnswer, assertListPair, figure, variant } from './answer';

const AT = Date.UTC(2026, 11, 14, 12, 0, 0);
const [ONE, TWO] = ['0190f000-0000-7000-8000-0000000007a1', '0190f000-0000-7000-8000-0000000007a2'];
const need = (cause: string, blocker: string | null) => ({ cause, blocker, since: '2026-12-14T08:00:00.000Z' });
const reading = { fetched_at: '2026-12-14T11:55:00.000Z', device_id: null, unreadable: false, windows: [] };
const listed = (id: string, fields: Record<string, unknown>) => ({ id, reading: null, need: null, ...fields });
const summary = (rows: Record<string, unknown>[], keys?: string[]) => ({
  ...answer(AT, variant(AT, rows)),
  ...(keys === undefined ? {} : { owner_requests: { count: keys.length, subscriptions: keys } }),
});
const refused = { state: 'exhausted', release: null, figure: figure(0, false, null) };

describe('assertListPair', () => {
  it('takes a pair the hub sends', () => {
    const list = {
      subscriptions: [
        listed(ONE, { reading, need: need('provider_refused', 'manual') }),
        listed(TWO, { need: need('token_expired', 'human_check') }),
      ],
    };
    assertListPair(
      list,
      summary([account(ONE, { measured_at: reading.fetched_at, ...refused }), account(TWO)], [ONE, TWO]),
    );
    // read at two instants: the list names a need the summary, read just before, does not name yet
    assertListPair(list, summary([account(ONE, { measured_at: reading.fetched_at, ...refused }), account(TWO)], [ONE]));
  });

  it('refuses a need `provider_refused` whose blocker is not `manual`', () => {
    const list = { subscriptions: [listed(ONE, { need: need('provider_refused', 'human_check') })] };
    expect(() => assertListPair(list, summary([account(ONE)], [ONE]))).toThrow(/blocker of/);
  });

  it('refuses a read record the provider refuses that the summary does not show used up at 0 %', () => {
    const list = { subscriptions: [listed(ONE, { reading, need: need('provider_refused', 'manual') })] };
    expect(() => assertListPair(list, summary([account(ONE, { measured_at: reading.fetched_at })], [ONE]))).toThrow(
      /refused/,
    );
  });

  it('refuses a named record without a need that names a blocker in the list', () => {
    const list = { subscriptions: [listed(ONE, { need: need('token_refused', null) }), listed(TWO, {})] };
    expect(() => assertListPair(list, summary([account(ONE)], [ONE]))).toThrow(/need of/);
    expect(() => assertListPair({ subscriptions: [] }, summary([account(ONE)], [ONE]))).toThrow(/listed/);
  });
});

describe('assertHubAnswer', () => {
  it('refuses a named record the hub does not verify', () => {
    expect(() => assertHubAnswer(summary([account(ONE, { verdict: 'unverifiable' })], [ONE]))).toThrow(/verdict of/);
  });
});
