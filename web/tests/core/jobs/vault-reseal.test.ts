// Job `vault-reseal` (ADR-904 S1e): the user's personal vault items under an older CK epoch are re-sealed under the
// newest one, only in the queue of the first verified org, serialized with the credential re-wrap, nothing after a
// sign-out; registered after the credential re-wrap on sign-in and the interval.
import { describe, expect, it } from 'vitest';
import { Secret } from '../../../src/core/crypto/secret';
import { backgroundJobs, type JobContext } from '../../../src/core/jobs';
import { job, resealVault } from '../../../src/core/jobs/vault-reseal';
import { selfWrap } from '../credentials/world';
import { ITEM, vaultWorld } from '../vault/vault-hub';

async function world() {
  const { t, hub } = await vaultWorld();
  t.hub.wraps.push(await selfWrap(t, 2, Secret.of(new Uint8Array(32).fill(8)), null));
  await hub.add(ITEM);
  const context: JobContext = {
    store: t.store,
    client: t.client,
    rootKey: t.platform.root,
    now: () => t.clock.now,
    persist: {
      loadPinned: async () => null,
      savePinned: async () => undefined,
      loadPlatformHead: async () => null,
      savePlatformHead: async () => undefined,
    },
  };
  return { t, hub, context };
}

describe('vault-reseal', () => {
  it('re-seals in the queue of the first verified org only', async () => {
    const { t, hub, context } = await world();
    const run = { org: t.org, trigger: 'login' as const, generation: t.store.generation };
    expect(await resealVault(context, run)).toBe(1);
    expect(hub.rows.get(ITEM)).toMatchObject({ version: 2, epoch: 2 });
    expect(await resealVault(context, { ...run, org: 'another-org' })).toBeNull();
    await job.run(context, run);
    expect(hub.puts).toHaveLength(1);
  });

  it('does nothing after a sign-out', async () => {
    const { t, hub, context } = await world();
    const run = { org: t.org, trigger: 'interval' as const, generation: t.store.generation - 1 };
    expect(await resealVault(context, run)).toBe(0);
    expect(hub.puts).toEqual([]);
  });

  it('is registered after the credential re-wrap on sign-in and the interval', () => {
    expect(job).toMatchObject({ name: 'vault-reseal', order: 37, triggers: ['login', 'interval'] });
    const names = backgroundJobs().map((item) => item.name);
    expect(names.indexOf('vault-reseal')).toBeGreaterThan(names.indexOf('credential-rewrap'));
  });
});
