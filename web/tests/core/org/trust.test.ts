// `core/org/trust.ts` (ADR-082 section 9.1 as amended): the org a superseded agent joined for bob waits for his
// explicit confirmation; `trustOrg` appends his `trust` entry once, after which the org's device is a reader of his
// credential key again and nothing waits any more.
import { describe, expect, it } from 'vitest';
import { credReaders } from '../../../src/core/log/wraps';
import { trustOrg, unconfirmedOrgs } from '../../../src/core/org/trust';
import { orgEntry } from '../../../src/core/store/slices/orgs';
import { trustWorld } from './trust-world';

describe('trustOrg', () => {
  it("confirms the org a superseded agent joined, once, and makes its devices readers of the user's key", async () => {
    const t = await trustWorld();
    const { bob, dev1 } = t.others;
    expect(unconfirmedOrgs(t.store)).toEqual([t.org]);
    expect(credReaders([t.world.state], bob.id)).toEqual(new Set([bob.id, t.bobBot2.id]));
    const done = await trustOrg(t.context, t.org);
    expect(done.built).not.toBeNull();
    const head = t.world.log!.entries.at(-1)!.body;
    expect(head).toMatchObject({ type: 'trust', subject: bob.id, by: bob.id });
    expect(orgEntry(t.store.getState().orgs, t.org).log!.state.member(bob.id)!.anchors).toEqual([bob.id]);
    expect(unconfirmedOrgs(t.store)).toEqual([]);
    expect(credReaders([t.world.state], bob.id)).toEqual(new Set([bob.id, t.bobBot2.id, dev1.id]));
    // nothing is left to confirm: no second entry
    const again = await trustOrg(t.context, t.org);
    expect(again.built).toBeNull();
    expect(t.world.log!.entries.at(-1)!.body.type).toBe('trust');
  });

  it('lists nothing without a signed-in user', async () => {
    const t = await trustWorld();
    t.store.update('me', (me) => ({ ...me, userId: null }));
    expect(unconfirmedOrgs(t.store)).toEqual([]);
  });
});
