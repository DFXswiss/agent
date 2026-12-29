// The organizations that hold a task by its urgency (`core/subscriptions/paused.ts`, ADR-1148 section 7.3) as their list
// page reads them: the hub makes the page after the request and names an order until it is there, one page leads to the
// next by the hub's cursor, and a malformed page is refused.
import { describe, expect, it } from 'vitest';
import orderAnswer from '../../../../contracts/fixtures/api/subscriptions-summary.response/valid/order.json';
import holdsPage from '../../../../contracts/fixtures/api/subscriptions-summary.response/valid/page-urgency-holds.json';
import type { RequestsContext } from '../../../src/core/requests/client';
import { readOrgHolds } from '../../../src/core/subscriptions/paused';
import { FakeClient } from '../tasks/world';

const SUMMARY = 'GET /v1/me/subscriptions/summary';
const PATH = '/v1/me/subscriptions/summary?part=urgency_holds&limit=100';

/** A hub that gives `answers` one after the other. */
function hub(...answers: unknown[]) {
  const client = new FakeClient();
  client.on(SUMMARY, () => answers.shift());
  return { context: { client } as unknown as RequestsContext, targets: () => client.calls.map((call) => call.target) };
}

describe('the organizations with paused tasks', () => {
  it('are asked for by the order of the hub until their page is there', async () => {
    const { context, targets } = hub(orderAnswer, { ...holdsPage, next_before: 'c1', total: 12 });
    expect(await readOrgHolds(context, null, 100)).toEqual({
      rows: [{ orgId: holdsPage.entries[0]!.org_id, held: 3 }],
      nextBefore: 'c1',
      truncated: false,
      total: 12,
    });
    expect(targets()).toEqual([PATH, `${PATH}&order=${orderAnswer.order.id}`]);
  });

  it('are read on after the cursor of the hub, which the last page has none of', async () => {
    const { context, targets } = hub(holdsPage);
    expect((await readOrgHolds(context, 'c 1', 100)).nextBefore).toBeNull();
    expect(targets()).toEqual([`${PATH}&before=c%201`]);
  });

  it('are unavailable when the page is malformed', async () => {
    for (const wrong of [null, { ...holdsPage, entries: 'x' }])
      await expect(readOrgHolds(hub(wrong).context, null, 100)).rejects.toMatchObject({ code: 'unavailable' });
  });
});
