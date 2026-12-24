// The hub answers with its database, and names the origin the pages are served from (03-api.md section 4.1).
import { expect, test, topic } from '../fixtures/environment.ts';

test(
  'the hub answers that it and its database work',
  topic('Service', 'Health', 'Service and its database answer'),
  async ({ request }) => {
    const health = await request.get('/v1/health');
    expect(health.status()).toBe(200);
    expect(await health.json()).toMatchObject({ ok: true, version: expect.any(String), commit: expect.any(String) });
  },
);

test(
  'the configuration names the origin of the pages',
  topic('Service', 'Health', 'Service settings fit this address'),
  async ({ request, baseURL }) => {
    const config = await request.get('/v1/config');
    expect(config.status()).toBe(200);
    expect(await config.json()).toMatchObject({ origin: baseURL });
  },
);
