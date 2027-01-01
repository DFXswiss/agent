// The market price list (`core/consumption/prices.ts`, ADR-477 section 7) as its pages are read: the newest one first,
// the next one by the hub's cursor, the hub's number of all, and no malformed page shown.
import { describe, expect, it, vi } from 'vitest';
import lastPage from '../../../../contracts/fixtures/api/market-prices.response/valid/basic.json';
import firstPage from '../../../../contracts/fixtures/api/market-prices.response/valid/page.json';
import { loadMarketPrices } from '../../../src/core/consumption/prices';
import type { RequestsContext } from '../../../src/core/requests/client';

const hub = (body: unknown) => {
  const request = vi.fn(async (_method: string, _target: string) => body);
  return { request, context: { client: { request } } as unknown as RequestsContext };
};

describe('the pages of the market prices', () => {
  it('lead from the newest one to the next by the cursor of the hub, with its number of all', async () => {
    const newest = hub(firstPage);
    const first = await loadMarketPrices(newest.context, 'org-1', null, 1);
    expect(first.prices.map((price) => price.priceId)).toEqual([2]);
    expect(first).toMatchObject({ nextBefore: firstPage.next_before, total: 2, inForce: firstPage.in_force });
    expect(newest.request.mock.calls).toEqual([['GET', '/v1/orgs/org-1/market-prices?limit=1']]);
    const further = hub(lastPage);
    const last = await loadMarketPrices(further.context, 'org-1', first.nextBefore, 1);
    expect(last.nextBefore).toBeNull();
    expect(further.request.mock.calls).toEqual([
      ['GET', `/v1/orgs/org-1/market-prices?before=${firstPage.next_before}&limit=1`],
    ]);
  });

  it('are unavailable when the answer is malformed', async () => {
    const { context } = hub({ ...firstPage, prices: 'x' });
    await expect(loadMarketPrices(context, 'org-1', null, 1)).rejects.toMatchObject({ code: 'unavailable' });
  });
});
