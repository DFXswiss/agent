// The names of the rules a list shows changes of (`src/core/work/rule-names.ts`): one read per rule, a name that cannot
// be read leaves the others, and a sign-out ends the reading.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { readNamesOf } from '../../../src/core/work/rule-names';
import { taskWorld } from '../tasks/world';

const [A, B] = ['0190f000-0000-7000-8000-0000000e0001', '0190f000-0000-7000-8000-0000000e0002'];
const refOf = (target: string) => new URLSearchParams(target.split('?')[1]).get('ref');

describe('readNamesOf', () => {
  it('asks for each rule alone and goes on behind one that fails', async () => {
    const t = await taskWorld();
    const route = `GET /v1/scopes/${t.org}/events`;
    t.client.on(route, (_body, target) => {
      if (refOf(target) === A) throw new HubError('unavailable', 503);
      return { events: [], next_before: null, head: 0 };
    });
    await readNamesOf(t.context, t.org, [A, B]);
    const calls = t.client.of(route);
    expect(calls.map((call) => refOf(call.target))).toEqual([A, B]);
    expect(calls.every((call) => call.target.includes('kinds=rule.profile'))).toBe(true);
  });

  it('stops at a sign-out', async () => {
    const t = await taskWorld();
    const route = `GET /v1/scopes/${t.org}/events`;
    t.client.on(route, () => {
      t.store.reset();
      return { events: [], next_before: null, head: 0 };
    });
    await readNamesOf(t.context, t.org, [A, B]);
    expect(t.client.of(route)).toHaveLength(1);
    expect(t.ingested).toEqual([]);
  });
});
