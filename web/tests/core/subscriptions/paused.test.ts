// The organizations that hold a task by its urgency (`core/subscriptions/paused.ts`, ADR-1148 section 7.3) as their list
// page reads them: the hub makes the page after the request and names an order until it is there, one page leads to the
// next by the hub's cursor, and a malformed page is refused.
import { describe, expect, it } from 'vitest';
import orderAnswer from '../../../../contracts/fixtures/api/subscriptions-summary.response/valid/order.json';
import holdsPage from '../../../../contracts/fixtures/api/subscriptions-summary.response/valid/page-urgency-holds.json';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import type { RequestsContext } from '../../../src/core/requests/client';
import { readOrgHolds } from '../../../src/core/subscriptions/paused';
import { FakeClient } from '../tasks/world';

const SUMMARY = 'GET /v1/me/subscriptions/summary';
/** The first page of one organization. */
const ONE = '/v1/me/subscriptions/summary?part=urgency_holds&limit=1';
const FIRST = holdsPage.entries[0]!;
/** The hub's cursor behind `FIRST`: its place in the list (the most held tasks first, then by ID) as b64u text. */
const CURSOR = b64uEncode(new TextEncoder().encode(JSON.stringify([-FIRST.held, FIRST.org_id])));

/** A hub that gives `answers` one after the other. */
function hub(...answers: unknown[]) {
  const client = new FakeClient();
  client.on(SUMMARY, () => answers.shift());
  return { context: { client } as unknown as RequestsContext, targets: () => client.calls.map((call) => call.target) };
}

describe('the organizations with paused tasks', () => {
  it('are asked for by the order of the hub until their page is there', async () => {
    const { context, targets } = hub(orderAnswer, { ...holdsPage, next_before: CURSOR, total: 2 });
    expect(await readOrgHolds(context, null, 1)).toEqual({
      rows: [{ orgId: FIRST.org_id, held: 3 }],
      nextBefore: CURSOR,
      truncated: false,
      total: 2,
    });
    expect(targets()).toEqual([ONE, `${ONE}&order=${orderAnswer.order.id}`]);
  });

  it('are read on after the cursor of the hub, which the last page has none of', async () => {
    const last = { ...FIRST, org_id: '019b76a3-b980-7001-8dcc-509a6f75849c', held: 1 };
    const { context, targets } = hub({ ...holdsPage, entries: [last], total: 2 });
    expect(await readOrgHolds(context, CURSOR, 1)).toEqual({
      rows: [{ orgId: last.org_id, held: 1 }],
      nextBefore: null,
      truncated: false,
      total: 2,
    });
    expect(targets()).toEqual([`${ONE}&before=${CURSOR}`]);
  });

  it('are unavailable when the page is malformed', async () => {
    for (const wrong of [null, { ...holdsPage, entries: 'x' }])
      await expect(readOrgHolds(hub(wrong).context, null, 100)).rejects.toMatchObject({ code: 'unavailable' });
  });
});
