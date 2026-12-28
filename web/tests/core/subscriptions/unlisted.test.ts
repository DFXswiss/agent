// The login of a subscription no list holds (ADR-1892 section 6e): the notification of its owner names it by its record
// ID, and `unlistedLogin` finds how it logs in - an own one of the first provider by its ID, by link and code or from its
// own mailbox, the second provider's own one on "Model access", an organization's of both providers on a device of its
// key - and finds nothing for an ID that is gone. Every address and token is invented.
import { describe, expect, it } from 'vitest';
import { Secret } from '../../../src/core/crypto/secret';
import { HubError } from '../../../src/core/net/signedFetch';
import { unlistedLogin } from '../../../src/core/subscriptions/unlisted';
import { manageWorld, MINE, P1, P2, programBody, SEAT } from '../credentials/manage-hub';
import { A, body, world } from '../credentials/sub-hub';
import { storedRecord } from '../credentials/world';

const MAILBOX = {
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: 'box@example.com',
  imap_password: 'not-real',
  email: 'box@example.com',
};
const nameless = (extra: Record<string, unknown> = {}) => body({ email: null, ...extra });

describe('the login of a subscription no list holds', () => {
  it('is the one of its record: by link and code, or from its own mailbox', async () => {
    const { t, hub } = await world();
    await hub.add(A, nameless({ name: 'Former' }));
    const input = { subscriptionId: A, mode: 'manual', plain: false };
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'claude', name: 'Former', input });
    await hub.add(A, nameless({ mailbox: MAILBOX }));
    expect(await unlistedLogin(t.context, A)).toEqual({
      kind: 'claude',
      name: null,
      input: { subscriptionId: A, mode: 'automatic', ownMailbox: true, plain: false },
    });
    // one that does not open here is logged in all the same: the login needs its ID only
    await hub.add(A, nameless({ name: 'Shut' }), { key: Secret.random() });
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'claude', name: null, input });
  });

  it('takes the record a form without an ID means by its ID too, and says when an older device may take it without', async () => {
    const { t, hub } = await world();
    await hub.add(A, nameless(), { primary: true });
    const input = { subscriptionId: A, mode: 'manual' };
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'claude', name: null, input: { ...input, plain: true } });
    // such a login would lose what the person set on it
    await hub.add(A, nameless({ note: 'Kept' }), { primary: true });
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'claude', name: null, input: { ...input, plain: false } });
  });

  it('is on "Model access" for the own subscription of the second provider', async () => {
    const { t, hub } = await world();
    // an older hub names the own login of the second provider by its kind only
    const record = await storedRecord(t, 'openai_subscription', programBody(), { id: MINE });
    t.client.on('GET /v1/me/credentials/openai_subscription', () => ({ record }));
    expect(await unlistedLogin(t.context, MINE)).toEqual({
      kind: 'page',
      path: '/subscriptions/access?renew=openai#settings-credentials',
    });
    await hub.add(MINE, programBody(), { primary: true, kind: 'openai_subscription' });
    expect(await unlistedLogin(t.context, MINE)).toMatchObject({ kind: 'page' });
    // any other ID is gone, or not the reader's to log in
    expect(await unlistedLogin(t.context, SEAT)).toBeNull();
  });

  it('is the organization’s own login of either provider', async () => {
    const w = await manageWorld();
    const org = w.t.org;
    await w.put(A, nameless({ name: 'Tessa' }));
    await w.put(P1, programBody(), { program: true, primary: true });
    await w.put(P2, programBody({ name: 'Second' }), { program: true });
    expect(await unlistedLogin(w.t.context, A)).toEqual({
      kind: 'claude',
      name: 'Tessa',
      org,
      input: { subscriptionId: A, mode: 'manual' },
    });
    // every one is named by its ID; `plain` only while a login without it on an older device would lose nothing
    const target = (subscriptionId: string, plain: boolean) => ({ org, subscriptionId, plain });
    expect(await unlistedLogin(w.t.context, P1)).toEqual({ kind: 'openai', name: null, target: target(P1, true) });
    expect(await unlistedLogin(w.t.context, P2)).toEqual({ kind: 'openai', name: 'Second', target: target(P2, false) });
    await w.put(P1, programBody(), { program: true, primary: true, key: Secret.random() });
    expect(await unlistedLogin(w.t.context, P1)).toEqual({ kind: 'openai', name: null, target: target(P1, false) });
  });

  it('is not guessed when the hub does not answer', async () => {
    const { t } = await world();
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    await expect(unlistedLogin(t.context, A)).rejects.toMatchObject({ code: 'unavailable' });
  });
});
