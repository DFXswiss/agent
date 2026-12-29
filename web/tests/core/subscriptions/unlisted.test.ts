// The login of a subscription no list holds (ADR-1892 section 6e): the notification of its owner names it by its record
// ID, and `unlistedLogin` finds how it logs in - a further one of either provider by link and code or from its own
// mailbox, an organization's on a device of its key, the own subscription of either provider on "Model access" - and
// finds nothing for an ID that is gone. Every address and token is invented.
import { describe, expect, it } from 'vitest';
import { Secret } from '../../../src/core/crypto/secret';
import { HubError } from '../../../src/core/net/signedFetch';
import { unlistedLogin } from '../../../src/core/subscriptions/unlisted';
import { manageWorld, MINE, P1, P2, programBody, SEAT } from '../credentials/manage-hub';
import { MAILBOX_FORMS } from '../credentials/mailbox-forms';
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
    const input = { program: 'claude', subscriptionId: A, mode: 'manual', stored: true };
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'link', name: 'Former', input });
    await hub.add(A, nameless({ mailbox: MAILBOX }));
    expect(await unlistedLogin(t.context, A)).toEqual({
      kind: 'link',
      name: null,
      input: { program: 'claude', subscriptionId: A, mode: 'automatic', stored: true, ownMailbox: true },
    });
    // one that does not open here is logged in all the same: the login needs its ID only
    await hub.add(A, nameless({ name: 'Shut' }), { key: Secret.random() });
    expect(await unlistedLogin(t.context, A)).toEqual({ kind: 'link', name: null, input });
  });

  it('is the same for a further one of the second provider', async () => {
    const { t, hub } = await world();
    const kind = 'openai_subscription';
    const input = { program: 'openai', subscriptionId: P2, mode: 'manual', stored: true };
    await hub.add(P2, programBody({ name: 'Former' }), { kind });
    expect(await unlistedLogin(t.context, P2)).toEqual({ kind: 'link', name: 'Former', input });
    await hub.add(P2, programBody({ mailbox: MAILBOX }), { kind });
    expect(await unlistedLogin(t.context, P2)).toEqual({
      kind: 'link',
      name: null,
      input: { ...input, mode: 'automatic', ownMailbox: true },
    });
    await hub.add(P2, programBody(), { kind, key: Secret.random() });
    expect(await unlistedLogin(t.context, P2)).toEqual({ kind: 'link', name: null, input });
  });

  it.each([
    { program: 'claude', kind: 'claude_subscription', login: nameless },
    { program: 'openai', kind: 'openai_subscription', login: programBody },
  ])('runs from an own mailbox in every form a device signs in to ($program)', async ({ program, kind, login }) => {
    const { t, hub } = await world();
    const w = await manageWorld();
    for (const { mailbox, signsIn } of MAILBOX_FORMS) {
      // one without a password is by link and code, and named by its ID, so the record keeps its mailbox
      const mode = signsIn ? { mode: 'automatic', ownMailbox: true } : { mode: 'manual' };
      const found = { kind: 'link', name: null, input: { program, subscriptionId: A, stored: true, ...mode } };
      await hub.add(A, login({ mailbox }), { kind });
      expect(await unlistedLogin(t.context, A)).toEqual(found);
      await w.put(A, login({ mailbox }), { program: program === 'openai' });
      expect(await unlistedLogin(w.t.context, A)).toEqual({ ...found, org: w.t.org });
    }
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
      input: { program: 'claude', subscriptionId: A, mode: 'manual', stored: true },
    });
    // the plain login is the primary one's; a further one is named by its ID, and so is one that does not open here
    const second = (id: string, name: string | null, plain = {}) => ({
      kind: 'link',
      name,
      org,
      input: { program: 'openai', subscriptionId: id, mode: 'manual', stored: true, ...plain },
    });
    expect(await unlistedLogin(w.t.context, P1)).toEqual(second(P1, null, { plain: true }));
    expect(await unlistedLogin(w.t.context, P2)).toEqual(second(P2, 'Second'));
    // with an own mailbox the primary one is named by its ID too, so no device loses the mailbox
    await w.put(P1, programBody({ mailbox: MAILBOX }), { program: true, primary: true });
    expect(await unlistedLogin(w.t.context, P1)).toEqual(second(P1, null, { mode: 'automatic', ownMailbox: true }));
    await w.put(P1, programBody(), { program: true, primary: true, key: Secret.random() });
    expect(await unlistedLogin(w.t.context, P1)).toEqual(second(P1, null));
  });

  it('is none for an answer whose record names no kind', async () => {
    const { t, hub } = await world();
    await hub.add(A, nameless());
    for (const record of ['junk', { header: 'junk' }]) {
      hub.rows.set(A, { ...hub.rows.get(A)!, record });
      expect(await unlistedLogin(t.context, A)).toBeNull();
    }
  });

  it('is asked for by nobody who signed out', async () => {
    const { t } = await world();
    const calls = t.client.calls.length;
    t.store.reset();
    await expect(unlistedLogin(t.context, A)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(t.client.calls).toHaveLength(calls);
  });

  it('is not guessed when the hub does not answer', async () => {
    const { t } = await world();
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    await expect(unlistedLogin(t.context, A)).rejects.toMatchObject({ code: 'unavailable' });
  });
});
