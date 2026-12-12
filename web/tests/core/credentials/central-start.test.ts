// `model.check` and `model.login` are sealed to the central executor the hub prefers for `model_access` and posted
// (ADR-1027); the sealing itself and the device's keys are the shared request client's (`core/requests/client.ts`).
import { describe, expect, it, vi } from 'vitest';

const calls: unknown[] = [];

vi.mock('../../../src/core/requests/client', async (original) => ({
  ...(await original<typeof import('../../../src/core/requests/client')>()),
  devicesFor: vi.fn(async (_context: unknown, purpose: string) => {
    calls.push(['devices', purpose]);
    return { devices: [], preferred: 'central-1' };
  }),
  prepareRequest: vi.fn(async (_context: unknown, input: unknown) => {
    calls.push(['prepare', input]);
    return { id: 'r1', input };
  }),
  submitRequest: vi.fn(async (_context: unknown, prepared: unknown) => {
    calls.push(['submit', prepared]);
    return 'pending';
  }),
}));

const { startModelCheck, startModelLogin } = await import('../../../src/core/credentials/central');

describe('check and login', () => {
  it('seal to the preferred central executor and post', async () => {
    const context = {} as never;
    expect(await startModelCheck(context, 'google_api_key')).toEqual({
      id: 'r1',
      input: { device: 'central-1', kind: 'model.check', body: { kind: 'google_api_key' } },
    });
    await startModelLogin(context, 'openai_subscription');
    expect(calls.map((call) => (call as unknown[])[0])).toEqual([
      'devices',
      'prepare',
      'submit',
      'devices',
      'prepare',
      'submit',
    ]);
    expect(calls[0]).toEqual(['devices', 'model_access']);
    expect((calls[4] as [string, { kind: string; body: unknown }])[1]).toEqual({
      device: 'central-1',
      kind: 'model.login',
      body: { kind: 'openai_subscription' },
    });
  });
});
