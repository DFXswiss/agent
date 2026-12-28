// The login of a subscription no list holds (ADR-1892 section 6e): the notification of its owner names it by its record
// ID, and `unlistedLogin` finds how it logs in - an own further one by link and code, from its own mailbox or, of the
// second provider, on a device of the user, the own subscription of either provider on "Model access", an organization's
// of both providers on a device of its key - and finds nothing for an ID that is gone. Every address and token is
// invented.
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
    const input = { subscriptionId: A, mode: 'manual' };
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'link', name: 'Former', input });
    await hub.add(A, nameless({ mailbox: MAILBOX }));
    expect(await unlistedLogin(t.context, A)).toEqual({
      kind: 'link',
      name: null,
      input: { subscriptionId: A, mode: 'automatic', ownMailbox: true },
    });
    // one that does not open here is logged in all the same: the login needs its ID only
    await hub.add(A, nameless({ name: 'Shut' }), { key: Secret.random() });
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'link', name: null, input });
  });

  it('is by its ID on a device of the user for a further one of the second provider', async () => {
    const { t, hub } = await world();
    await hub.add(P2, programBody({ name: 'Former' }), { kind: 'openai_subscription' });
    expect(await unlistedLogin(t.context, P2)).toEqual({ kind: 'device', name: 'Former', subscriptionId: P2 });
    await hub.add(P2, programBody(), { kind: 'openai_subscription', key: Secret.random() });
    expect(await unlistedLogin(t.context, P2)).toEqual({ kind: 'device', name: null, subscriptionId: P2 });
  });

  it('is on "Model access" for the own subscription of either provider', async () => {
    const { t, hub } = await world();
    const access = { kind: 'page', path: '/subscriptions/access?renew=1#settings-credentials' };
    await hub.add(A, nameless(), { primary: true });
    expect(await unlistedLogin(t.context, A)).toEqual(access);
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
      kind: 'link',
      name: 'Tessa',
      org,
      input: { subscriptionId: A, mode: 'manual' },
    });
    // the plain login is the primary one's; a further one is named by its ID, and so is one that does not open here
    expect(await unlistedLogin(w.t.context, P1)).toEqual({ kind: 'device', name: null, org });
    expect(await unlistedLogin(w.t.context, P2)).toEqual({ kind: 'device', name: 'Second', org, subscriptionId: P2 });
    await w.put(P1, programBody(), { program: true, primary: true, key: Secret.random() });
    expect(await unlistedLogin(w.t.context, P1)).toEqual({ kind: 'device', name: null, org, subscriptionId: P1 });
  });

  it('is not guessed when the hub does not answer', async () => {
    const { t } = await world();
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    await expect(unlistedLogin(t.context, A)).rejects.toMatchObject({ code: 'unavailable' });
  });
});
